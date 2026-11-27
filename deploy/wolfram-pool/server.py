"""Pre-warmed Wolfram kernel pool. Each evaluation destroys its kernel."""

import base64
import json
import os
import queue
import select
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from wolframclient.language.expression import WLSymbol
from wolframclient.serializers import export

PROTOCOL_VERSION = "minerva.runtime/2"
MAX_WXF_BYTES = 1_048_576
MAX_HTTP_BYTES = 2_097_152
MAX_ERROR_CHARS = 500
POOL_SIZE = int(os.environ.get("WOLFRAM_POOL_SIZE", "2"))
PORT = int(os.environ.get("PORT", "8088"))


class ProtocolError(Exception):
    pass


def system(name: str):
    return WLSymbol(f"System`{name}")


def validate_request_wxf(payload: bytes) -> None:
    if len(payload) > MAX_WXF_BYTES:
        raise ProtocolError("wxf exceeds byte limit")
    if payload.startswith(b"8C"):
        raise ProtocolError("compressed wxf rejected")
    if not payload.startswith(b"8:"):
        raise ProtocolError("wxf header must be uncompressed 8:")


def evaluation_expression(payload: bytes, wall_clock_sec: int):
    res = WLSymbol("res")
    value = WLSymbol("value")
    deserialized = system("BinaryDeserialize")(payload, system("HoldComplete"))
    failed = WLSymbol("$Failed")
    timed = system("TimeConstrained")(system("ReleaseHold")(deserialized), int(wall_clock_sec), failed)
    serialized = system("With")(
        system("List")(system("Set")(value, res)),
        system("BinarySerialize")(
            system("HoldComplete")(value),
            system("Rule")(system("PerformanceGoal"), "Speed"),
        ),
    )
    body = system("If")(system("SameQ")(res, failed), "timeout", serialized)
    return system("Module")(system("List")(res), system("CompoundExpression")(system("Set")(res, timed), body))


def client_disconnected(connection: socket.socket) -> bool:
    try:
        readable, _, _ = select.select([connection], [], [], 0)
    except (OSError, ValueError):
        return True
    if not readable:
        return False
    try:
        peeked = connection.recv(1, socket.MSG_PEEK)
    except OSError:
        return True
    return peeked == b""


def wait_for(thread: threading.Thread, deadline: float, disconnected, abort) -> None:
    while thread.is_alive():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            abort()
            raise TimeoutError("wall clock exceeded")
        thread.join(min(0.2, remaining))
        if disconnected is not None and disconnected():
            abort()
            raise ConnectionError("client disconnected")


def _as_bytes(value: object) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, bytearray):
        return bytes(value)
    if isinstance(value, list) and all(isinstance(item, int) for item in value):
        return bytes(value)
    raise ProtocolError("kernel result is not a byte string")


class Kernel:
    def __init__(self) -> None:
        from wolframclient.evaluation import WolframLanguageSession

        self.session = WolframLanguageSession(STARTUP_TIMEOUT=180)
        self.session.start()
        self.engine_version = str(self.session.evaluate(WLSymbol("$Version")))
        self._down = False

    def evaluate(self, payload: bytes, wall_clock_sec: int, *, disconnected=None) -> bytes:
        validate_request_wxf(payload)
        holder: dict[str, object] = {}

        def run() -> None:
            try:
                holder["output"] = self.session.evaluate(evaluation_expression(payload, wall_clock_sec))
            except Exception as exc:
                holder["error"] = exc

        thread = threading.Thread(target=run)
        thread.start()
        wait_for(thread, time.monotonic() + wall_clock_sec + 5, disconnected, self.terminate)
        if "error" in holder:
            raise holder["error"]  # type: ignore[misc]
        output = holder.get("output")
        if output == "timeout":
            raise TimeoutError("wall clock exceeded")
        data = _as_bytes(output)
        if not data.startswith(b"8:"):
            raise ProtocolError("kernel returned a non-8: payload")
        return data

    def terminate(self) -> None:
        if self._down:
            return
        self._down = True
        process = getattr(getattr(self.session, "kernel_controller", None), "kernel_process", None)
        try:
            self.session.terminate()
        finally:
            if process is not None and process.poll() is None:
                process.kill()


class Pool:
    def __init__(self, size: int) -> None:
        self.available: queue.Queue[Kernel] = queue.Queue()
        self.lock = threading.Lock()
        self.replenishing = 0
        self.capacity = size
        for _ in range(size):
            self.available.put(Kernel())

    def evaluate(self, payload: bytes, wall_clock_sec: int, max_output_bytes: int, *, disconnected=None) -> dict:
        validate_request_wxf(payload)
        try:
            kernel = self.available.get(timeout=max(5, wall_clock_sec))
        except queue.Empty as exc:
            raise TimeoutError("no kernel available") from exc
        version = kernel.engine_version
        try:
            output = kernel.evaluate(payload, wall_clock_sec, disconnected=disconnected)
            if len(output) > max_output_bytes:
                raise ProtocolError("output exceeds byte limit")
            return {
                "status": "ok",
                "wxf_base64": base64.b64encode(output).decode("ascii"),
                "engine_version": version,
            }
        finally:
            try:
                kernel.terminate()
            finally:
                threading.Thread(target=self._replace, daemon=True).start()

    def _replace(self) -> None:
        with self.lock:
            self.replenishing += 1
        try:
            for _attempt in range(3):
                try:
                    self.available.put(Kernel())
                    return
                except Exception:
                    time.sleep(2)
        finally:
            with self.lock:
                self.replenishing -= 1

    def health(self) -> dict:
        return {"capacity": self.capacity, "ready": self.available.qsize(), "replenishing": self.replenishing}


class Handler(BaseHTTPRequestHandler):
    pool: Pool

    def do_GET(self) -> None:
        if self.path != "/health":
            self.send_error(404)
            return
        self._json(200, self.pool.health())

    def do_POST(self) -> None:
        if self.path != "/eval":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        if length > MAX_HTTP_BYTES:
            self._json(400, {"status": "error", "error_code": "protocol", "error": "request too large"})
            return
        try:
            incoming = json.loads(self.rfile.read(length) or b"{}")
            if incoming.get("protocol_version") != PROTOCOL_VERSION or "code" in incoming:
                raise ProtocolError("protocol")
            payload = base64.b64decode(incoming["wxf_base64"], validate=True)
            result = self.pool.evaluate(
                payload,
                int(incoming.get("wall_clock_sec", 120)),
                int(incoming.get("max_output_bytes", MAX_WXF_BYTES)),
                disconnected=lambda: client_disconnected(self.connection),
            )
            self._json(200, result)
        except Exception as exc:
            self._json(500, {"status": "error", "error_code": "runtime", "error": str(exc)[:MAX_ERROR_CHARS]})

    def _json(self, status: int, body: dict) -> None:
        encoded = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, fmt: str, *args) -> None:
        return


def main() -> None:
    pool = Pool(POOL_SIZE)
    Handler.pool = pool
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
