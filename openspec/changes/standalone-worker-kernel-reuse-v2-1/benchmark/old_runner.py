"""Read-only client benchmark for the pinned old Worker and its /eval runtime.

Run with PYTHONPATH pointing at the isolated baseline backend/src. The script
never starts, stops, or edits a Docker container. It prints one JSON line per
attempt; unavailable internal stage measurements are represented as null.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixtures", type=Path, default=Path(__file__).with_name("fixtures.json"))
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--pool-url", default="http://127.0.0.1:8099")
    parser.add_argument("--repetitions", type=int, default=30)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("repetitions must be positive")

    raw = args.fixtures.read_bytes()
    fixture = json.loads(raw)
    if fixture["source_commit"] != "c472d11cb4b7801d637ebbb6433cb6b591f92c94":
        parser.error("fixture commit differs from pinned baseline")
    cases = fixture["cases"]
    if not cases or len({case["id"] for case in cases}) != len(cases):
        parser.error("cases must be nonempty and have unique IDs")
    print(json.dumps({"event": "plan", "fixture_sha256": hashlib.sha256(raw).hexdigest(),
                      "case_ids": [case["id"] for case in cases], "repetitions": args.repetitions,
                      "pool_url": args.pool_url}, sort_keys=True), flush=True)
    if args.dry_run:
        return

    from minerva.registry import load_registry
    from minerva.runtime.client import HttpKernelRuntime
    from minerva.worker import Worker

    worker = Worker(load_registry(args.registry), None, HttpKernelRuntime(args.pool_url))
    for repetition in range(args.repetitions):
        for case in cases:
            started = time.perf_counter_ns()
            try:
                result = worker.run(case["request"])
                status = result.get("execution_status")
                error = None
            except Exception as exc:
                status = None
                error = f"{type(exc).__name__}: {str(exc)[:500]}"
            elapsed_ms = (time.perf_counter_ns() - started) / 1_000_000
            print(json.dumps({"event": "attempt", "case_id": case["id"],
                              "repetition": repetition, "elapsed_total_client_ms": elapsed_ms,
                              "execution_status": status, "expected_execution_status": case["expected_execution_status"],
                              "success": status == case["expected_execution_status"], "error": error,
                              "queue_ms": None, "evaluate_ms": None, "serialize_ms": None,
                              "cleanup_ms": None, "kernel_pid": None}, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
