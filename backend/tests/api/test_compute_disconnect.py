import asyncio
import json
import socket
import threading
import time
from pathlib import Path

import uvicorn
from wolframclient.language import wl
from wolframclient.serializers import export

from minerva.api import create_app
from minerva.compute.models import EngineEnvironment
from minerva.registry import load_registry
from minerva.runtime.reuse_pool import ReusableKernelPool
from minerva.worker.standalone import StandaloneWorker


ENV = EngineEnvironment(engine_version="15.0.0", system_id="Linux-x86-64")
REGISTRY = load_registry(Path(__file__).resolve().parents[2] / "registry" / "operators.yaml")
BODY = json.dumps({
    "schema_version": "minerva.compute-request/1",
    "operator": {"id": "algebra.simplify", "version": "1"},
    "arguments": {"expression": {"int": "2"}}, "publish": {"ports": ["result"]},
}).encode()
RESULT = export(wl.HoldComplete(wl.Association(
    wl.Rule("execution", "succeeded"), wl.Rule("solver", "computed"),
    wl.Rule("ports", wl.Association(wl.Rule("result", wl.Association(
        wl.Rule("kind", "expression"), wl.Rule("relation", "equivalent"),
        wl.Rule("value", 2), wl.Rule("series_semantics", wl.Null),
        wl.Rule("generated_conditions", wl.List()),
    )))),
    wl.Rule("checks", wl.List(wl.Association(
        wl.Rule("method", "symbolic_identity"), wl.Rule("method_version", "1"),
        wl.Rule("scope", "algebra.simplify"), wl.Rule("status", "passed"),
        wl.Rule("evidence_kind", "symbolic"),
    ))),
    wl.Rule("conditions", wl.Association(wl.Rule("generated", "satisfiable"))),
)), target_format="wxf")


class Kernel:
    def __init__(self, evaluate, cleanup=None):
        self.pid = 100
        self.environment = ENV
        self.dead = False
        self.evaluate = evaluate
        self._cleanup = cleanup or (lambda scope, timeout_ms: True)

    def cleanup(self, scope, *, timeout_ms):
        return self._cleanup(scope, timeout_ms)

    def terminate(self, *, timeout_ms):
        self.dead = True
        return True


def wait_until(predicate, timeout=2):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def read_http(sock, timeout=2):
    sock.settimeout(timeout)
    data = bytearray()
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data.extend(chunk)
    header, _, rest = bytes(data).partition(b"\r\n\r\n")
    status = int(header.split(b" ", 2)[1])
    length = 0
    for line in header.split(b"\r\n")[1:]:
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":", 1)[1].strip())
    while len(rest) < length:
        chunk = sock.recv(4096)
        if not chunk:
            break
        rest += chunk
    return status, rest[:length]


def send_post(port):
    sock = socket.create_connection(("127.0.0.1", port))
    head = (
        "POST /api/v1/compute HTTP/1.1\r\n"
        "Host: 127.0.0.1\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(BODY)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode()
    sock.sendall(head + BODY)
    return sock


def send_get(port, path):
    sock = socket.create_connection(("127.0.0.1", port))
    sock.sendall(
        f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n".encode()
    )
    try:
        return read_http(sock)
    finally:
        sock.close()


class Server:
    def __init__(self, pool, *, until_ready=True):
        self.pool = pool
        self.until_ready = until_ready
        worker = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
        self.app = create_app(REGISTRY, worker=worker, pool=pool)
        self.port = free_port()
        config = uvicorn.Config(
            self.app, host="127.0.0.1", port=self.port, log_level="warning", access_log=False,
        )
        self.server = uvicorn.Server(config)
        self.server.install_signal_handlers = lambda: None
        self.thread = threading.Thread(target=lambda: asyncio.run(self.server.serve()), daemon=True)

    def __enter__(self):
        self.thread.start()
        wait_until(self._healthy)
        return self

    def _healthy(self):
        try:
            status, body = send_get(self.port, "/health")
        except OSError:
            return False
        return status == 200 and (not self.until_ready or json.loads(body)["ready"] == 1)

    def __exit__(self, *_args):
        self.server.should_exit = True
        self.thread.join(2)
        self.pool.close()


def test_queued_http_disconnect_never_evaluates_or_stores_a_job():
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def evaluate(payload, *, timeout_ms):
        calls.append(payload)
        entered.set()
        release.wait(2)
        return RESULT

    pool = ReusableKernelPool(lambda: Kernel(evaluate), size=1, environment=ENV, queue_timeout_ms=2000)
    with Server(pool) as server:
        paths = {getattr(route, "path", "") for route in server.app.routes}
        assert "/api/v1/compute" in paths
        assert not any("{request_id}" in path or "job" in path or "attempt" in path for path in paths)
        holder = send_post(server.port)
        assert entered.wait(2)
        queued = send_post(server.port)
        wait_until(lambda: pool.health()["pending"] == 1)
        queued.close()
        wait_until(lambda: pool.health()["pending"] == 0)
        assert len(calls) == 1
        time.sleep(0.05)
        assert len(calls) == 1
        missing, _ = send_get(server.port, "/api/v1/compute/later")
        assert missing == 404
        release.set()
        status, body = read_http(holder)
        holder.close()
        assert status == 200
        assert json.loads(body)["outcome"]["outputs"]["result"]["payload"] == {"int": "2"}
        assert len(calls) == 1


def test_http_disconnect_during_evaluation_retires_the_kernel_once():
    entered = threading.Event()
    release = threading.Event()
    calls = []
    created = []

    def evaluate(payload, *, timeout_ms):
        calls.append(payload)
        entered.set()
        release.wait(2)
        return RESULT

    def factory():
        kernel = Kernel(evaluate)
        kernel.pid = 40 + len(created)
        created.append(kernel)
        return kernel

    pool = ReusableKernelPool(factory, size=1, environment=ENV, terminate_timeout_ms=200)
    with Server(pool) as server:
        sock = send_post(server.port)
        assert entered.wait(2)
        sock.close()
        wait_until(lambda: created[0].dead)
        assert len(calls) == 1
        time.sleep(0.05)
        assert len(calls) == 1
        release.set()
        wait_until(lambda: pool.health()["ready"] == 1)
        assert len(created) == 2
        assert pool.slots()[0]["generation"] == 2
        follow = send_post(server.port)
        status, body = read_http(follow)
        follow.close()
        assert status == 200
        assert json.loads(body)["outcome"]["execution_status"] == "succeeded"
        assert len(calls) == 2


def test_http_disconnect_after_result_capture_reuses_the_kernel():
    cleaning = threading.Event()
    release = threading.Event()
    created = []

    def evaluate(payload, *, timeout_ms):
        return RESULT

    def cleanup(scope, timeout_ms):
        cleaning.set()
        release.wait(2)
        return True

    def factory():
        kernel = Kernel(evaluate, cleanup)
        kernel.pid = 70 + len(created)
        created.append(kernel)
        return kernel

    pool = ReusableKernelPool(factory, size=1, environment=ENV, cleanup_timeout_ms=2000)
    with Server(pool) as server:
        sock = send_post(server.port)
        assert cleaning.wait(2)
        sock.close()
        time.sleep(0.05)
        assert created[0].dead is False
        assert pool.health()["cleaning"] == 1
        release.set()
        wait_until(lambda: pool.health()["ready"] == 1)
        assert len(created) == 1
        follow = send_post(server.port)
        status, body = read_http(follow, timeout=3)
        follow.close()
        assert status == 200
        assert json.loads(body)["outcome"]["outputs"]["result"]["payload"] == {"int": "2"}
        assert pool.slots()[0]["pid"] == created[0].pid
        assert created[0].dead is False


def test_http_serves_health_while_a_kernel_warms_and_the_request_stays_queued():
    release = threading.Event()
    evaluations = []

    def evaluate(payload, *, timeout_ms):
        evaluations.append(payload)
        return RESULT

    def factory():
        release.wait(2)
        return Kernel(evaluate)

    pool = ReusableKernelPool(
        factory, size=1, environment=ENV, queue_timeout_ms=300, startup_timeout_ms=5_000,
    )
    with Server(pool, until_ready=False) as server:
        status, body = send_get(server.port, "/health")
        health = json.loads(body)
        assert status == 200
        assert health["status"] == "starting"
        assert health["ready"] == 0
        response_status, response = read_http(send_post(server.port), timeout=2)
        assert response_status == 503
        assert json.loads(response)["error"]["code"] == "queue_timeout"
        assert evaluations == []
        release.set()


def test_environment_mismatch_does_not_execute_the_program():
    evaluations = []
    created = []

    def evaluate(payload, *, timeout_ms):
        evaluations.append(payload)
        return RESULT

    def factory():
        kernel = Kernel(evaluate)
        kernel.environment = EngineEnvironment(engine_version="other", system_id="other")
        created.append(kernel)
        return kernel

    pool = ReusableKernelPool(
        factory, size=1, environment=ENV, max_start_attempts=1, retry_interval_ms=0,
        terminate_timeout_ms=200,
    )
    with Server(pool, until_ready=False) as server:
        wait_until(lambda: pool.health()["unavailable_slots"] == 1)
        status, body = read_http(send_post(server.port), timeout=2)
        assert status == 503
        assert json.loads(body)["error"]["code"] == "pool_unavailable"
        assert evaluations == []
        assert created[0].dead is True


def test_server_shutdown_terminates_a_kernel_that_finishes_starting_late():
    entered = threading.Event()
    release = threading.Event()
    created = []

    def factory():
        kernel = Kernel(lambda payload, timeout_ms: RESULT)
        created.append(kernel)
        entered.set()
        release.wait(2)
        return kernel

    pool = ReusableKernelPool(factory, size=1, environment=ENV, startup_timeout_ms=5_000)
    server = Server(pool, until_ready=False)
    server.__enter__()
    try:
        assert entered.wait(2)
        assert pool.health()["status"] == "starting"
    finally:
        server.server.should_exit = True
        server.thread.join(2)
    release.set()
    wait_until(lambda: created[0].dead)
    server.pool.close()
