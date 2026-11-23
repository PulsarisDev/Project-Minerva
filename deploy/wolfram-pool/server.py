"""Pre-warmed Wolfram kernel pool. Each evaluation destroys its kernel."""

import json
import os
import queue
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from wolframclient.evaluation import WolframLanguageSession

POOL_SIZE = int(os.environ.get("WOLFRAM_POOL_SIZE", "2"))
PORT = int(os.environ.get("PORT", "8088"))


class Kernel:
    def __init__(self) -> None:
        self.session = WolframLanguageSession(STARTUP_TIMEOUT=180)
        self.session.start()

    def evaluate(self, code: str, wall_clock_sec: int) -> str:
        holder: dict[str, object] = {}

        def run() -> None:
            try:
                wrapped = f"TimeConstrained[({code}), {int(wall_clock_sec)}]"
                holder["output"] = str(self.session.evaluate(wrapped))
            except Exception as exc:
                holder["error"] = exc

        thread = threading.Thread(target=run)
        thread.start()
        thread.join(wall_clock_sec + 5)
        if thread.is_alive():
            self.terminate()
            raise RuntimeError("wall clock exceeded")
        if "error" in holder:
            raise holder["error"]  # type: ignore[misc]
        return str(holder.get("output", ""))

    def terminate(self) -> None:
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
        for _ in range(size):
            self.available.put(Kernel())

    def evaluate(self, code: str, wall_clock_sec: int, max_output_bytes: int) -> dict:
        kernel = self.available.get()
        try:
            output = kernel.evaluate(code, wall_clock_sec)
            if output == "$Aborted":
                raise RuntimeError("wall clock exceeded")
            if len(output.encode()) > max_output_bytes:
                raise RuntimeError("output exceeds 1 MiB")
            return {"status": "ok", "output": output}
        finally:
            try:
                kernel.terminate()
            finally:
                threading.Thread(target=self._replace, daemon=True).start()

    def _replace(self) -> None:
        with self.lock:
            self.replenishing += 1
        try:
            self.available.put(Kernel())
        finally:
            with self.lock:
                self.replenishing -= 1

    def health(self) -> dict:
        return {
            "capacity": POOL_SIZE,
            "ready": self.available.qsize(),
            "replenishing": self.replenishing,
        }


POOL = Pool(POOL_SIZE)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path != "/health":
            self.send_error(404)
            return
        body = json.dumps(POOL.health()).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        if self.path != "/eval":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length) or b"{}")
        try:
            result = POOL.evaluate(
                payload["code"],
                int(payload.get("wall_clock_sec", 120)),
                int(payload.get("max_output_bytes", 1048576)),
            )
            status = 200
        except Exception as exc:
            result = {"status": "error", "error": str(exc)}
            status = 500
        body = json.dumps(result).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args) -> None:
        return


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
