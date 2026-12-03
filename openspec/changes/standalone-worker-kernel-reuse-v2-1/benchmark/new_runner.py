"""Same client split as the old baseline, against the current pool.

The old clock covered three pieces: prepare on the host, one HTTP round trip
that only executes the program, then parse and acceptance on the host. This
script does those three pieces with the current StandaloneWorker. The HTTP
server is a measurement fixture; the product service still has no /eval route.

Run the server inside the compute image. Run the client on the host.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def public_request(case: dict) -> dict:
    request = case["request"]
    return {
        "schema_version": "minerva.compute-request/1",
        "operator": request["operator"],
        "symbols": request["context"]["symbols"],
        "assumptions": [],
        "arguments": request["arguments"],
        "publish": request["publish"],
    }


class HttpExecutePool:
    """Host-side pool. evaluate() is one HTTP call; the validator stays here."""

    def __init__(self, url: str) -> None:
        self.url = url.rstrip("/") + "/eval"

    def evaluate(self, payload, *, wall_time_ms, max_output_bytes, scope, validator,
                 cancellation=None, diagnostic=None):
        del cancellation, diagnostic
        from minerva.runtime.reuse_pool import PoolFault

        body = json.dumps({
            "wxf_base64": base64.b64encode(payload).decode("ascii"),
            "wall_time_ms": wall_time_ms,
            "max_output_bytes": max_output_bytes,
            "scope": scope,
        }).encode("utf-8")
        request = urllib.request.Request(
            self.url, data=body, headers={"content-type": "application/json"}, method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                parsed = json.loads(response.read())
        except urllib.error.HTTPError as exc:
            detail = json.loads(exc.read().decode("utf-8") or "{}")
            raise PoolFault(detail.get("code", "kernel_failed"), str(detail.get("message", ""))[:500]) from exc
        raw = base64.b64decode(parsed["wxf_base64"])
        return {
            "wxf": raw, "parsed": validator(raw), "environment": parsed["environment"],
            "timings_ms": parsed.get("timings_ms") or {},
        }


def serve(size: int) -> None:
    import os

    from minerva.compute.models import EngineEnvironment
    from minerva.runtime.reuse_pool import PoolFault, create_kernel_pool
    from minerva.runtime.wolfram_kernel import WolframKernel

    environment = EngineEnvironment(
        engine_version=os.environ["WOLFRAM_ENGINE_VERSION"],
        system_id=os.environ["WOLFRAM_SYSTEM_ID"],
    )
    pool = create_kernel_pool(WolframKernel, size=size, environment=environment)
    pool.start()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            return

        def do_GET(self):
            if self.path != "/health":
                self.send_error(404)
                return
            self._send(200, pool.health())

        def do_POST(self):
            if self.path != "/eval":
                self.send_error(404)
                return
            length = int(self.headers.get("content-length", "0"))
            data = json.loads(self.rfile.read(length))
            try:
                result = pool.evaluate(
                    base64.b64decode(data["wxf_base64"]),
                    wall_time_ms=data["wall_time_ms"],
                    max_output_bytes=data["max_output_bytes"],
                    scope=data["scope"],
                    validator=lambda raw: raw,
                    cancellation=None,
                )
            except PoolFault as exc:
                self._send(500, {"code": exc.code, "message": str(exc)[:500]})
                return
            environment_value = result["environment"]
            if hasattr(environment_value, "model_dump"):
                environment_value = environment_value.model_dump(mode="json")
            self._send(200, {
                "wxf_base64": base64.b64encode(result["wxf"]).decode("ascii"),
                "environment": environment_value,
                "timings_ms": result.get("timings_ms") or {},
            })

        def _send(self, status, body):
            encoded = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--size", type=int, default=1)
    parser.add_argument("--fixtures", type=Path)
    parser.add_argument("--registry", type=Path)
    parser.add_argument("--url")
    parser.add_argument("--repetitions", type=int, default=30)
    args = parser.parse_args()
    if args.serve:
        serve(args.size)
        return

    from minerva.compute.adapters import adapt_public_request
    from minerva.compute.models import EngineEnvironment
    from minerva.registry import load_registry
    from minerva.worker.standalone import StandaloneWorker

    raw = args.fixtures.read_bytes()
    fixture = json.loads(raw)
    cases = fixture["cases"]
    print(json.dumps({
        "event": "plan", "client": "host-prepare-http-execute-parse",
        "fixture_sha256": hashlib.sha256(raw).hexdigest(),
        "case_ids": [case["id"] for case in cases], "repetitions": args.repetitions,
        "url": args.url, "size": args.size,
    }, sort_keys=True), flush=True)
    environment = EngineEnvironment(
        engine_version="15.0.0 for Linux x86 (64-bit) (May 26, 2026)",
        system_id="Linux-x86-64",
    )
    worker = StandaloneWorker(
        load_registry(args.registry), environment=environment, pool=HttpExecutePool(args.url),
    )
    for repetition in range(args.repetitions):
        for case in cases:
            body = public_request(case)
            started = time.perf_counter_ns()
            error = None
            status = None
            timings = {}
            try:
                prepared = worker.prepare(adapt_public_request(body, request_id=f"{case['id']}-{repetition}"))
                if prepared.status != "ready" or prepared.manifest is None:
                    status = prepared.status
                    error = prepared.error.code if prepared.error is not None else prepared.status
                else:
                    outcome = worker.execute(prepared.manifest)
                    status = outcome.execution_status
                    timings = outcome.timings_ms or {}
                    if outcome.error is not None and status != case["expected_execution_status"]:
                        error = outcome.error.code
            except Exception as exc:
                error = f"{type(exc).__name__}: {str(exc)[:500]}"
            elapsed_ms = (time.perf_counter_ns() - started) / 1_000_000
            print(json.dumps({
                "event": "attempt", "case_id": case["id"], "repetition": repetition,
                "size": args.size, "elapsed_total_client_ms": elapsed_ms,
                "execution_status": status,
                "expected_execution_status": case["expected_execution_status"],
                "success": status == case["expected_execution_status"], "error": error,
                "queue_ms": timings.get("queue"), "evaluate_ms": timings.get("evaluate"),
                "serialize_ms": timings.get("serialize"), "cleanup_ms": timings.get("cleanup"),
                "kernel_pid": None,
            }, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
