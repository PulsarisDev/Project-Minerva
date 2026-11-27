import pytest
from pathlib import Path

from minerva.runtime.pool import KernelPool, PoolError


class FakeKernel:
    live = 0

    def __init__(self, crash: bool = False) -> None:
        self.symbols: dict[str, str] = {}
        self.dead = False
        self.crash = crash
        FakeKernel.live += 1

    def evaluate(self, payload: bytes, wall_clock_sec: int, max_output_bytes: int) -> dict:
        if self.crash or b"CRASH" in payload:
            raise PoolError("kernel exited")
        if wall_clock_sec <= 0:
            raise PoolError("wall clock exceeded")
        if payload == b"BIG":
            return {"status": "ok", "output": "x" * (max_output_bytes + 1)}
        if payload.startswith(b"SET "):
            name, value = payload.removeprefix(b"SET ").split(b"=", 1)
            self.symbols[name.decode()] = value.decode()
            return {"status": "ok", "output": value.decode()}
        if payload.startswith(b"HAS "):
            name = payload.removeprefix(b"HAS ").decode()
            return {"status": "ok", "output": "True" if name in self.symbols else "False"}
        return {"status": "ok", "output": payload.decode()}

    def terminate(self) -> None:
        self.dead = True
        FakeKernel.live -= 1


def test_task_finishes_on_a_fresh_kernel_with_no_leftover_symbols():
    created: list[FakeKernel] = []

    def factory() -> FakeKernel:
        kernel = FakeKernel()
        created.append(kernel)
        return kernel

    pool = KernelPool(factory, size=2)
    pool.evaluate(b"SET x=1", wall_clock_sec=120, max_output_bytes=1048576)
    second = pool.evaluate(b"HAS x", wall_clock_sec=120, max_output_bytes=1048576)
    assert second["output"] == "False"
    assert created[0].dead
    assert pool.ready_count() == 2


def test_crashed_kernel_is_replaced_and_the_next_task_runs():
    def factory() -> FakeKernel:
        return FakeKernel(crash=len(FakeKernel.live) == 0 if False else False)

    kernels: list[FakeKernel] = []

    def sequenced() -> FakeKernel:
        kernel = FakeKernel(crash=len(kernels) == 0)
        kernels.append(kernel)
        return kernel

    pool = KernelPool(sequenced, size=1)
    with pytest.raises(PoolError, match="kernel exited"):
        pool.evaluate(b"CRASH", wall_clock_sec=120, max_output_bytes=1048576)
    result = pool.evaluate(b"HAS x", wall_clock_sec=120, max_output_bytes=1048576)
    assert result["output"] == "False"
    assert pool.ready_count() == 1


def test_output_over_one_mebibyte_fails_and_destroys_the_kernel():
    created: list[FakeKernel] = []

    def factory() -> FakeKernel:
        kernel = FakeKernel()
        created.append(kernel)
        return kernel

    pool = KernelPool(factory, size=1)
    with pytest.raises(PoolError, match="1 MiB"):
        pool.evaluate(b"BIG", wall_clock_sec=120, max_output_bytes=1048576)
    assert created[0].dead
    assert pool.ready_count() == 1


def test_request_headers_and_with_substitution_template_are_fixed():
    import importlib.util

    path = Path(__file__).resolve().parents[3] / "deploy" / "wolfram-pool" / "server.py"
    spec = importlib.util.spec_from_file_location("minerva_pool_server", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    with pytest.raises(module.ProtocolError):
        module.validate_request_wxf(b"8C:abc")
    with pytest.raises(module.ProtocolError):
        module.validate_request_wxf(b"code")
    expression = module.evaluation_expression(b"8:C\x02", 3)
    rendered = repr(expression)
    assert "With" in rendered
    assert "HoldComplete" in rendered
    assert "BinarySerialize" in rendered


def _post_wxf(expr: object, *, wall: int = 30, limit: int = 100000):
    import base64

    import httpx
    from wolframclient.serializers import export

    payload = export(expr, target_format="wxf")
    return httpx.post(
        "http://127.0.0.1:8088/eval",
        json={
            "protocol_version": "minerva.runtime/2",
            "wxf_base64": base64.b64encode(payload).decode("ascii"),
            "wall_clock_sec": wall,
            "max_output_bytes": limit,
        },
        timeout=max(wall + 30, 60),
    )


def _decoded(response):
    import base64

    from minerva.ir.wxf_reader import read_wxf, unwrap_transport

    body = response.json()
    assert "display" not in body
    node = unwrap_transport(read_wxf(base64.b64decode(body["wxf_base64"])))
    return node


@pytest.mark.wolfram
def test_live_pool_returns_values_not_symbols_and_recovers():
    import httpx
    from wolframclient.language import System
    from wolframclient.language.expression import WLSymbol

    health = httpx.get("http://127.0.0.1:8088/health", timeout=5).json()
    assert health["capacity"] >= 1
    value = _decoded(_post_wxf(2))
    assert getattr(value, "value", None) == 2
    assigned = _post_wxf(System.CompoundExpression(System.Set(WLSymbol("Global`x"), 1), 1))
    assert assigned.status_code == 200
    probe = _decoded(_post_wxf(System.If(System.ValueQ(WLSymbol("Global`x")), "leak", "clean")))
    assert getattr(probe, "value", None) == "clean"
    assert _post_wxf(System.Pause(5), wall=1).status_code == 500
    assert _post_wxf(System.StringJoin(*["a"] * 50), limit=10).status_code == 500
    assert _post_wxf(System.Quit()).status_code == 500
    recovered = _decoded(_post_wxf(System.Plus(1, 1), wall=60))
    assert getattr(recovered, "value", None) == 2


@pytest.mark.wolfram
def test_residual_above_one_millionth_is_rejected():
    from minerva.ir.unparser import system
    from minerva.worker import _acceptance
    from minerva.worker.programs import _near_zero

    failed = _decoded(_post_wxf(_near_zero(system("Rational")(1, 1000))))
    assert getattr(failed, "value", None) == "failed"
    assert _acceptance("failed", "satisfiable", "computed") == ("rejected", "verification_passed")
    passed = _decoded(_post_wxf(_near_zero(0)))
    assert getattr(passed, "value", None) == "passed"


@pytest.mark.wolfram
def test_exact_and_approximate_values_round_trip_through_the_kernel():
    import base64

    from minerva.ir.parser import parse_output
    from minerva.ir.unparser import Compiler, compile_ast
    from minerva.ir.wxf_reader import read_wxf, unwrap_transport

    big = "1" + "0" * 40
    expr = compile_ast(
        {
            "vector": [
                {"int": big},
                {"rational": ["1", "3"]},
                {"approx": {"value": "1.250", "precision": "16.5"}},
                {"approx": {"value": "1.25", "accuracy": "0"}},
            ]
        },
        Compiler(),
    )
    response = _post_wxf(expr, wall=60)
    assert response.status_code == 200, response.text
    parsed = parse_output(unwrap_transport(read_wxf(base64.b64decode(response.json()["wxf_base64"]))), Compiler())
    values = parsed["payload"]["vector"]
    assert values[0] == {"int": big}
    assert values[1] == {"rational": ["1", "3"]}
    assert values[2]["approx"]["precision"] == "16.5"
    # Accuracy 0 is an absolute uncertainty of 1, which WXF stores as precision Log10[Abs[value]].
    assert values[3]["approx"]["value"].startswith("1.25")
    assert float(values[3]["approx"]["precision"]) == pytest.approx(0.09691001300805642, abs=1e-8)


@pytest.mark.wolfram
def test_two_live_evaluations_do_not_share_a_kernel():
    import concurrent.futures

    from wolframclient.language import System
    from wolframclient.language.expression import WLSymbol

    def alone(name: str, other: str):
        return System.CompoundExpression(
            System.Set(WLSymbol(f"Global`{name}"), 1),
            System.Pause(2),
            System.If(System.ValueQ(WLSymbol(f"Global`{other}")), "shared", "alone"),
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        first, second = executor.map(_post_wxf, [alone("x", "y"), alone("y", "x")])
    assert first.status_code == 200
    assert second.status_code == 200
    assert getattr(_decoded(first), "value", None) == "alone"
    assert getattr(_decoded(second), "value", None) == "alone"


@pytest.mark.wolfram
def test_pool_size_comes_from_configuration():
    import httpx

    health = httpx.get("http://127.0.0.1:8088/health", timeout=5).json()
    assert health["capacity"] == 2
    assert "ready" in health
