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

    def evaluate(self, code: str, wall_clock_sec: int, max_output_bytes: int) -> dict:
        if self.crash or "CRASH" in code:
            raise PoolError("kernel exited")
        if wall_clock_sec <= 0:
            raise PoolError("wall clock exceeded")
        if code == "BIG":
            return {"status": "ok", "output": "x" * (max_output_bytes + 1)}
        if code.startswith("SET "):
            name, value = code.removeprefix("SET ").split("=", 1)
            self.symbols[name] = value
            return {"status": "ok", "output": value}
        if code.startswith("HAS "):
            name = code.removeprefix("HAS ")
            return {"status": "ok", "output": "True" if name in self.symbols else "False"}
        return {"status": "ok", "output": code}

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
    pool.evaluate("SET x=1", wall_clock_sec=120, max_output_bytes=1048576)
    second = pool.evaluate("HAS x", wall_clock_sec=120, max_output_bytes=1048576)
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
        pool.evaluate("CRASH", wall_clock_sec=120, max_output_bytes=1048576)
    result = pool.evaluate("HAS x", wall_clock_sec=120, max_output_bytes=1048576)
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
        pool.evaluate("BIG", wall_clock_sec=120, max_output_bytes=1048576)
    assert created[0].dead
    assert pool.ready_count() == 1


@pytest.mark.wolfram
def test_live_pool_drops_symbols_and_recovers_from_timeout_and_crash():
    import httpx

    base = "http://127.0.0.1:8088"
    health = httpx.get(f"{base}/health", timeout=5).json()
    assert health["capacity"] >= 1

    first = httpx.post(
        f"{base}/eval",
        json={"code": "x = 1; 1", "wall_clock_sec": 30, "max_output_bytes": 1000},
        timeout=60,
    )
    assert first.status_code == 200
    second = httpx.post(
        f"{base}/eval",
        json={"code": 'If[ValueQ[x], "leak", "clean"]', "wall_clock_sec": 30, "max_output_bytes": 1000},
        timeout=60,
    )
    assert second.status_code == 200
    assert "clean" in second.json()["output"]

    timed = httpx.post(
        f"{base}/eval",
        json={"code": "Pause[5]; 1", "wall_clock_sec": 1, "max_output_bytes": 1000},
        timeout=30,
    )
    assert timed.status_code == 500

    huge = httpx.post(
        f"{base}/eval",
        json={"code": 'StringJoin @@ Table["a", {50}]', "wall_clock_sec": 30, "max_output_bytes": 10},
        timeout=60,
    )
    assert huge.status_code == 500

    crashed = httpx.post(
        f"{base}/eval",
        json={"code": "Quit[]", "wall_clock_sec": 30, "max_output_bytes": 1000},
        timeout=60,
    )
    assert crashed.status_code == 500
    recovered = httpx.post(
        f"{base}/eval",
        json={"code": "1+1", "wall_clock_sec": 60, "max_output_bytes": 1000},
        timeout=180,
    )
    assert recovered.status_code == 200
    assert recovered.json()["output"] == "2"


@pytest.mark.wolfram
def test_two_live_evaluations_do_not_share_a_kernel():
    import concurrent.futures
    import httpx

    base = "http://127.0.0.1:8088"

    def run(code: str) -> httpx.Response:
        return httpx.post(
            f"{base}/eval",
            json={"code": code, "wall_clock_sec": 30, "max_output_bytes": 1000},
            timeout=60,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        first, second = executor.map(
            run,
            [
                'x = 1; Pause[2]; If[ValueQ[y], "shared", "alone"]',
                'y = 1; Pause[2]; If[ValueQ[x], "shared", "alone"]',
            ],
        )
    assert first.status_code == 200
    assert second.status_code == 200
    assert "alone" in first.json()["output"]
    assert "alone" in second.json()["output"]


@pytest.mark.wolfram
def test_pool_size_comes_from_configuration(tmp_path):
    import os
    import subprocess
    import time
    import httpx

    license_dir = os.environ.get("WOLFRAM_LICENSE_DIR")
    if not license_dir:
        root = Path(__file__).resolve().parents[3]
        for line in (root / ".env").read_text(encoding="utf-8").splitlines():
            if line.startswith("WOLFRAM_LICENSE_DIR="):
                license_dir = line.split("=", 1)[1].strip()
    name = "minerva-pool-size-check"
    subprocess.run(["docker", "rm", "-f", name], check=False, capture_output=True)
    started = subprocess.run(
        [
            "docker", "run", "-d", "--name", name, "--platform", "linux/amd64",
            "-e", "WOLFRAM_POOL_SIZE=1",
            "-v", f"{license_dir}:/home/wolframengine/.WolframEngine/Licensing:ro",
            "-p", "127.0.0.1:8087:8088",
            "--user", "999:999",
            "minerva-wolfram-pool",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    try:
        deadline = time.time() + 180
        health = None
        while time.time() < deadline:
            try:
                response = httpx.get("http://127.0.0.1:8087/health", timeout=2)
                health = response.json()
                if health.get("ready", 0) >= 1:
                    break
            except (httpx.HTTPError, ValueError):
                time.sleep(2)
        assert health is not None
        assert health["capacity"] == 1
        assert health["ready"] >= 1
    finally:
        subprocess.run(["docker", "rm", "-f", name], check=False, capture_output=True)
        del started
