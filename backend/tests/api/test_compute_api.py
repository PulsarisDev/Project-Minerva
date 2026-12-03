import asyncio
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from wolframclient.language import wl
from wolframclient.serializers import export

from minerva.api import create_app
from minerva.compute.adapters import adapt_public_request
from minerva.compute.models import EngineEnvironment
from minerva.compute.models import ExecutionManifest
from minerva.compute.manifest_io import load_manifest, save_manifest
from minerva.registry import load_registry
from minerva.runtime.reuse_pool import PoolFault
from minerva.worker.standalone import StandaloneWorker


REGISTRY = load_registry(Path(__file__).resolve().parents[2] / "registry" / "operators.yaml")
ENV = EngineEnvironment(engine_version="15.0.0", system_id="Linux-x86-64")


def request():
    return {
        "schema_version": "minerva.compute-request/1",
        "operator": {"id": "algebra.simplify", "version": "1"},
        "arguments": {"expression": {"int": "2"}}, "publish": {"ports": ["result"]},
    }


def result_wxf(check_status="passed"):
    return export(wl.HoldComplete(wl.Association(
        wl.Rule("execution", "succeeded"), wl.Rule("solver", "computed"),
        wl.Rule("ports", wl.Association(wl.Rule("result", wl.Association(
            wl.Rule("kind", "expression"), wl.Rule("relation", "equivalent"),
            wl.Rule("value", 2), wl.Rule("series_semantics", wl.Null),
            wl.Rule("generated_conditions", wl.List()),
        )))),
        wl.Rule("checks", wl.List(wl.Association(
            wl.Rule("method", "symbolic_identity"), wl.Rule("method_version", "1"),
            wl.Rule("scope", "algebra.simplify"), wl.Rule("status", check_status),
            wl.Rule("evidence_kind", "symbolic"),
        ))),
        wl.Rule("conditions", wl.Association(wl.Rule("generated", "satisfiable"))),
    )), target_format="wxf")


class FakePool:
    def __init__(self, fault=None, check_status="passed"):
        self.fault = fault
        self.check_status = check_status
        self.calls = 0
        self.capacity = 1
        self.max_pending = 2

    def evaluate(self, payload, **options):
        self.calls += 1
        if self.fault:
            raise PoolFault(self.fault)
        raw = result_wxf(self.check_status)
        return {"wxf": raw, "parsed": options["validator"](raw),
                "environment": ENV, "timings_ms": {"evaluate": 1.0}}

    def health(self):
        return {"status": "available", "capacity": 1, "ready": 1, "busy": 0,
                "cleaning": 0, "replenishing": 0, "quarantined": 0,
                "unavailable_slots": 0, "pending": 0, "last_error": None}


def client(fault=None, check_status="passed"):
    pool = FakePool(fault, check_status)
    worker = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
    return TestClient(create_app(REGISTRY, worker=worker, pool=pool)), pool


def test_compute_api_returns_manifest_complete_math_and_health_without_database(tmp_path):
    app, pool = client()
    response = app.post("/api/v1/compute", json=request())
    assert response.status_code == 200
    body = response.json()
    assert body["manifest"]["program_wxf_base64"]
    saved = tmp_path / "manifest.json"
    save_manifest(saved, ExecutionManifest.model_validate(body["manifest"]))
    assert load_manifest(saved).manifest_hash == body["manifest"]["manifest_hash"]
    assert body["outcome"]["outputs"]["result"]["payload"] == {"int": "2"}
    assert body["outcome"]["outputs"]["result"]["acceptance"]["status"] == "accepted"
    assert pool.calls == 1
    assert app.get("/health").json()["status"] == "available"
    assert app.post("/eval", json={}).status_code == 404
    assert app.post("/api/compute", json=request()).status_code == 404
    assert app.get("/").status_code == 200
    assert pool.calls == 1


def test_requests_share_one_pool_and_the_directory_does_not_execute(monkeypatch):
    from minerva import api

    def forbidden(*args, **kwargs):
        raise AssertionError("a request constructed a pool")

    app, pool = client()
    monkeypatch.setattr(api, "create_kernel_pool", forbidden)
    assert app.get("/").status_code == 200
    assert app.get("/api/operators").status_code == 200
    assert app.post("/eval", json={"source": "1+1"}).status_code == 404
    assert app.post("/api/compute", json=request()).status_code == 404
    assert pool.calls == 0
    assert app.post("/api/v1/compute", json=request()).status_code == 200
    assert app.post("/api/v1/compute", json=request()).status_code == 200
    assert pool.calls == 2


def test_compute_api_preserves_math_block_and_rejected_candidate():
    app, pool = client()
    blocked = request()
    blocked["assumptions"] = [{"const": "false"}]
    response = app.post("/api/v1/compute", json=blocked)
    assert response.status_code == 200
    assert response.json()["manifest"] is None
    assert response.json()["outcome"]["execution_status"] == "precondition_blocked"
    assert pool.calls == 0

    app, pool = client(check_status="failed")
    candidate = app.post("/api/v1/compute", json=request())
    assert candidate.status_code == 200
    assert candidate.json()["outcome"]["outputs"]["result"]["acceptance"]["status"] == "rejected"
    assert pool.calls == 1


def test_compute_api_rejects_duplicate_json_and_explicit_memory_limit():
    app, pool = client()
    duplicate = app.post("/api/v1/compute", content='{"schema_version":1,"schema_version":2}',
                         headers={"content-type": "application/json"})
    assert duplicate.status_code == 400
    assert duplicate.json()["error"]["code"] == "duplicate_key"
    bad = request()
    bad["limits"] = {"memory_mb": None}
    response = app.post("/api/v1/compute", json=bad)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unsupported_configuration"
    assert response.json()["error"]["field"] == "memory_mb"
    assert pool.calls == 0


def test_compute_api_bounds_streamed_request_and_complete_response(monkeypatch):
    from minerva import api

    app, pool = client()
    large = app.post("/api/v1/compute", content=b"{" + b" " * 1_048_576 + b"}",
                     headers={"content-type": "application/json"})
    assert large.status_code == 413
    assert large.json()["error"]["code"] == "request_too_large"
    monkeypatch.setattr(api, "MAX_RESPONSE_BYTES", 100)
    response = app.post("/api/v1/compute", json=request())
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "output_limit_exceeded"
    assert response.json()["outcome"] is None
    assert pool.calls == 1


def test_missing_required_operator_argument_has_structured_reason():
    app, pool = client()
    invalid = request()
    invalid["arguments"] = {}
    response = app.post("/api/v1/compute", json=invalid)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"
    assert response.json()["error"]["reason_code"] == "insufficient_parameters"
    assert pool.calls == 0


def test_app_factory_uses_baked_registry_location(monkeypatch):
    from minerva import api

    path = Path(__file__).resolve().parents[2] / "registry" / "operators.yaml"
    monkeypatch.setenv("WOLFRAM_ENGINE_VERSION", ENV.engine_version)
    monkeypatch.setenv("WOLFRAM_SYSTEM_ID", ENV.system_id)
    monkeypatch.setattr(api, "ReusableKernelPool", lambda *args, **kwargs: FakePool())
    monkeypatch.setenv("MINERVA_REGISTRY_PATH", str(path.parent / "missing.yaml"))
    with pytest.raises(FileNotFoundError):
        api.app()
    monkeypatch.setenv("MINERVA_REGISTRY_PATH", str(path))
    service = TestClient(api.app())
    assert len(service.get("/api/operators").json()) == 13


@pytest.mark.parametrize("settings", [
    {"WEB_CONCURRENCY": "2"},
    {"UVICORN_WORKERS": "2"},
    {"WEB_CONCURRENCY": "nope"},
])
def test_extra_web_workers_do_not_create_a_pool(monkeypatch, settings):
    import sys

    from minerva import api

    monkeypatch.setenv("WOLFRAM_ENGINE_VERSION", ENV.engine_version)
    monkeypatch.setenv("WOLFRAM_SYSTEM_ID", ENV.system_id)
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.delenv("UVICORN_WORKERS", raising=False)
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "argv", ["uvicorn"])
    calls = []
    monkeypatch.setattr(api, "create_kernel_pool", lambda *args, **kwargs: calls.append(1))
    with pytest.raises(RuntimeError, match="one web worker"):
        api.app()
    assert calls == []


def test_workers_flag_cannot_multiply_pool_capacity(monkeypatch):
    import sys

    from minerva import api

    monkeypatch.setenv("WOLFRAM_ENGINE_VERSION", ENV.engine_version)
    monkeypatch.setenv("WOLFRAM_SYSTEM_ID", ENV.system_id)
    monkeypatch.setattr(sys, "argv", ["uvicorn", "minerva.api:app", "--workers", "3"])
    calls = []
    monkeypatch.setattr(api, "create_kernel_pool", lambda *args, **kwargs: calls.append(1))
    with pytest.raises(RuntimeError, match="one web worker"):
        api.app()
    assert calls == []


def test_deploy_entrypoint_is_one_worker_and_compose_has_one_service():
    root = Path(__file__).resolve().parents[3]
    dockerfile = (root / "deploy" / "compute" / "Dockerfile").read_text()
    compose = (root / "deploy" / "docker-compose.yml").read_text()
    assert '"--workers", "1"' in dockerfile
    assert "8088" not in compose
    assert "replicas:" not in compose
    assert compose.count("services:") == 1
    assert "postgres" not in compose.lower()


@pytest.mark.parametrize("code,http_status", [
    ("queue_full", 503), ("queue_timeout", 503), ("pool_unavailable", 503),
    ("execution_timeout", 504), ("protocol_error", 500),
])
def test_compute_api_maps_stable_pool_errors(code, http_status):
    app, pool = client(code)
    response = app.post("/api/v1/compute", json=request())
    assert response.status_code == http_status
    assert response.json()["error"]["code"] == code
    assert response.json()["outcome"]["outputs"] == {}
    assert pool.calls == 1


class _HoldingPool(FakePool):
    def __init__(self):
        super().__init__()
        self.release = threading.Event()

    def evaluate(self, payload, **options):
        self.calls += 1
        if not self.release.wait(timeout=3):
            raise PoolFault("kernel_failed", "held evaluation was not released")
        raw = result_wxf(self.check_status)
        return {"wxf": raw, "parsed": options["validator"](raw),
                "environment": ENV, "timings_ms": {"evaluate": 1.0}}


def test_http_rejects_excess_concurrency_before_the_pool_queue():
    asyncio.run(_excess_concurrency())


async def _excess_concurrency():
    pool = _HoldingPool()
    worker = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
    app = create_app(REGISTRY, worker=worker, pool=pool)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        tasks = [asyncio.create_task(client.post("/api/v1/compute", json=request())) for _ in range(4)]
        done, pending = await asyncio.wait(tasks, timeout=2, return_when=asyncio.FIRST_COMPLETED)
        try:
            assert len(done) == 1
            rejected = done.pop().result()
            body = rejected.json()
            assert rejected.status_code == 503
            assert body["error"]["code"] == "queue_full"
            assert body["error"]["stage"] == "queue"
            assert body["outcome"]["execution_status"] == "not_executed"
            assert body["outcome"]["outputs"] == {}
            assert body["manifest"]["manifest_hash"]
            assert pool.calls <= pool.capacity + pool.max_pending
            health = await asyncio.wait_for(client.get("/health"), timeout=0.5)
            assert health.status_code == 200
            assert not pool.release.is_set()
        finally:
            pool.release.set()
        finished = [rejected] + list(await asyncio.wait_for(asyncio.gather(*pending), timeout=3))
    statuses = sorted(item.status_code for item in finished)
    assert statuses == [200, 200, 200, 503]
    assert pool.calls == pool.capacity + pool.max_pending
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        follow = await client.post("/api/v1/compute", json=request())
    assert follow.status_code == 200
    assert pool.calls == pool.capacity + pool.max_pending + 1


def test_queued_http_request_does_not_hold_an_execution_thread():
    asyncio.run(_queued_http_request_does_not_hold_an_execution_thread())


async def _queued_http_request_does_not_hold_an_execution_thread():
    from minerva import api as api_module
    from minerva.runtime.reuse_pool import ReusableKernelPool

    entered = threading.Event()
    release = threading.Event()
    active = 0

    class Kernel:
        pid = 11
        environment = ENV

        def evaluate(self, payload, *, timeout_ms):
            entered.set()
            release.wait(3)
            return result_wxf()

        def cleanup(self, scope, *, timeout_ms):
            return True

        def terminate(self, *, timeout_ms):
            return True

    real_to_thread = api_module.asyncio.to_thread

    async def counting_to_thread(func, *args, **kwargs):
        nonlocal active
        tracked = getattr(func, "__name__", "") == "execute_and_finish"
        if tracked:
            active += 1
        try:
            return await real_to_thread(func, *args, **kwargs)
        finally:
            if tracked:
                active -= 1

    pool = ReusableKernelPool(Kernel, size=1, environment=ENV, max_pending=1, queue_timeout_ms=2000)
    pool.start()
    worker = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
    app = create_app(REGISTRY, worker=worker, pool=pool)
    api_module.asyncio.to_thread = counting_to_thread
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            first = asyncio.create_task(client.post("/api/v1/compute", json=request()))
            for _ in range(200):
                if entered.is_set():
                    break
                await asyncio.sleep(0.01)
            else:
                raise AssertionError("kernel was not leased")
            second = asyncio.create_task(client.post("/api/v1/compute", json=request()))
            for _ in range(200):
                if pool.health()["pending"] == 1:
                    break
                await asyncio.sleep(0.01)
            else:
                raise AssertionError("second request did not queue")
            await asyncio.sleep(0.05)
            assert active == 1
            third = await asyncio.wait_for(client.post("/api/v1/compute", json=request()), timeout=1)
            assert third.status_code == 503
            assert third.json()["error"]["code"] == "queue_full"
            assert active == 1
            assert pool.health()["pending"] == 1
            release.set()
            assert (await asyncio.wait_for(first, timeout=3)).status_code == 200
            assert (await asyncio.wait_for(second, timeout=3)).status_code == 200
    finally:
        release.set()
        api_module.asyncio.to_thread = real_to_thread
        pool.close()


def test_manifest_rejection_returns_an_unused_lease():
    from minerva.runtime.reuse_pool import ReusableKernelPool

    class Kernel:
        pid = 3
        environment = ENV

        def evaluate(self, payload, *, timeout_ms):
            raise AssertionError("rejected manifest must not evaluate")

        def cleanup(self, scope, *, timeout_ms):
            return True

        def terminate(self, *, timeout_ms):
            return True

    pool = ReusableKernelPool(Kernel, size=1, environment=ENV)
    pool.start()
    try:
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and pool.health()["ready"] != 1:
            time.sleep(0.01)
        assert pool.health()["ready"] == 1
        worker = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
        prepared = worker.prepare(adapt_public_request(request(), request_id="lease-return"))
        assert prepared.manifest is not None
        bad = prepared.manifest.model_copy(update={"manifest_hash": "0" * 64})
        lease = pool._acquire(None)
        assert pool.health()["busy"] == 1
        outcome = worker.execute(bad, lease=lease)
        assert outcome.error is not None
        assert outcome.error.code == "manifest_invalid"
        assert pool.health()["ready"] == 1
        assert pool.health()["busy"] == 0
    finally:
        pool.close()


def test_cancelled_request_signals_execute_and_holds_admission_until_it_finishes():
    asyncio.run(_cancelled_request_holds_admission())


async def _cancelled_request_holds_admission():
    pool = _HoldingPool()
    pool.capacity = 1
    pool.max_pending = 1
    pool.flags: list[threading.Event] = []
    original = pool.evaluate

    def evaluate(payload, **options):
        pool.flags.append(options["cancellation"])
        return original(payload, **options)

    pool.evaluate = evaluate
    worker = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
    app = create_app(REGISTRY, worker=worker, pool=pool)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        first = asyncio.create_task(client.post("/api/v1/compute", json=request()))
        second = asyncio.create_task(client.post("/api/v1/compute", json=request()))
        for _ in range(200):
            if pool.calls >= 2:
                break
            await asyncio.sleep(0.01)
        else:
            pool.release.set()
            raise AssertionError("two executions did not start")
        first.cancel()
        try:
            await first
            raise AssertionError("cancelled request completed instead of raising")
        except asyncio.CancelledError:
            pass
        try:
            assert pool.calls == 2
            assert sum(flag.is_set() for flag in pool.flags) == 1
            third = await asyncio.wait_for(client.post("/api/v1/compute", json=request()), timeout=1)
            assert third.status_code == 503
            assert third.json()["error"]["code"] == "queue_full"
            assert pool.calls == 2
        finally:
            pool.release.set()
        second_response = await asyncio.wait_for(second, timeout=3)
    assert second_response.status_code == 200
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        follow = await client.post("/api/v1/compute", json=request())
    assert follow.status_code == 200
    assert pool.calls == 3


def test_prepare_leaves_the_event_loop_free_for_health():
    asyncio.run(_health_during_prepare())


async def _health_during_prepare():
    pool = FakePool()
    worker = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
    entered = threading.Event()
    release = threading.Event()
    original = worker.prepare

    def blocked(frozen, **kwargs):
        entered.set()
        if not release.wait(timeout=3):
            raise TimeoutError("prepare stayed blocked")
        return original(frozen, **kwargs)

    worker.prepare = blocked
    app = create_app(REGISTRY, worker=worker, pool=pool)
    loop = asyncio.get_running_loop()
    observed: dict = {}

    def watch_health(client):
        assert entered.wait(timeout=2)
        future = asyncio.run_coroutine_threadsafe(client.get("/health"), loop)
        try:
            observed["health"] = future.result(timeout=0.5)
        except Exception as exc:
            observed["error"] = exc
        finally:
            release.set()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        watcher = threading.Thread(target=watch_health, args=(client,))
        watcher.start()
        response = await client.post("/api/v1/compute", json=request())
        watcher.join(timeout=5)
    assert not watcher.is_alive()
    assert "error" not in observed
    assert observed["health"].status_code == 200
    assert response.status_code == 200
    assert pool.calls == 1
