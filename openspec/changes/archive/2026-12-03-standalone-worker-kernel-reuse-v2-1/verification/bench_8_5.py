"""New-version sequential benchmark for the frozen v2.1 gates.

Thirty repetitions of the three fixture cases, first at n=1, then at n=2,
in one container with the same CPU, memory and PID limits as the old run.
The live compute container is left running. Prints a summary JSON object and
writes one JSON line per attempt to the path in argv[1].
"""

from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

from minerva.compute.adapters import adapt_public_request
from minerva.runtime.reuse_pool import create_kernel_pool
from minerva.runtime.wolfram_kernel import WolframKernel
from minerva.worker.standalone import ExecutionContext, StandaloneWorker

from soak_8_4 import CASES, ENV, REGISTRY, request_body

GATES = json.loads(Path("/change/benchmark/gates.json").read_text())
REPETITIONS = GATES["sampling"]["repetitions_per_case"]


def percentile(values, fraction):
    ordered = sorted(values)
    if not ordered:
        return None
    return ordered[math.ceil(len(ordered) * fraction) - 1]


def run_attempt(worker, pool, index, repetition, case_id, operator, arguments, port):
    started = time.monotonic()
    body = request_body(operator, arguments, port)
    prepared = worker.prepare(adapt_public_request(body, request_id=f"{case_id}-{index}"))
    if prepared.status != "ready" or prepared.manifest is None:
        return {
            "index": index, "repetition": repetition, "case_id": case_id,
            "prepare": prepared.status, "success": False,
            "elapsed_ms": (time.monotonic() - started) * 1000,
        }
    outcome = worker.execute(prepared.manifest, ExecutionContext(request_id=f"{case_id}-{index}"))
    last = pool.diagnostics()[-1] if pool.diagnostics() else {}
    success = outcome.execution_status == "succeeded"
    return {
        "index": index, "repetition": repetition, "case_id": case_id,
        "prepare": "ready", "execution_status": outcome.execution_status,
        "error": outcome.error.code if outcome.error else None,
        "success": success,
        "elapsed_ms": (time.monotonic() - started) * 1000,
        "pid": last.get("pid"), "reused": last.get("reused"),
        "timings_ms": outcome.timings_ms,
    }


def summarize(size, attempts, cold_ready_ms):
    successes = [item for item in attempts if item["success"]]
    times = [item["elapsed_ms"] for item in successes]
    all_ms = sum(item["elapsed_ms"] for item in attempts)
    pids = [item.get("pid") for item in attempts if item.get("pid") is not None]
    rules = GATES["rules"][f"n{size}"]
    measured = {
        "attempts": len(attempts),
        "successes": len(successes),
        "failure_count": len(attempts) - len(successes),
        "success_p50_ms": percentile(times, 0.50),
        "success_p95_ms": percentile(times, 0.95),
        "sequential_success_throughput_per_s": (len(successes) / (all_ms / 1000)) if all_ms else None,
        "distinct_pids": sorted(set(pids)),
        "pid_uses": {str(pid): pids.count(pid) for pid in sorted(set(pids))},
        "cold_ready_ms": cold_ready_ms,
    }
    measured["gate"] = {
        "success_p50_ms": measured["success_p50_ms"] is not None and measured["success_p50_ms"] <= rules["success_p50_ms_max"],
        "success_p95_ms": measured["success_p95_ms"] is not None and measured["success_p95_ms"] <= rules["success_p95_ms_max"],
        "throughput": measured["sequential_success_throughput_per_s"] is not None and measured["sequential_success_throughput_per_s"] >= rules["sequential_success_throughput_per_s_min"],
        "failures": measured["failure_count"] <= rules["failure_count_max"],
    }
    measured["gate_met"] = all(measured["gate"].values())
    return measured


def run_size(size, emit):
    pool = create_kernel_pool(WolframKernel, size=size, environment=ENV)
    started = time.monotonic()
    pool.start()
    deadline = time.monotonic() + 180
    health = pool.health()
    while time.monotonic() < deadline and health["ready"] < size and health["status"] != "unavailable":
        time.sleep(0.2)
        health = pool.health()
    cold_ready_ms = (time.monotonic() - started) * 1000
    emit({"event": "startup", "size": size, "health": health, "cold_ready_ms": cold_ready_ms, "slots": pool.slots()})
    attempts = []
    if health["ready"] < size:
        emit({"event": "close", "size": size, "health": pool.health()})
        pool.close()
        return summarize(size, attempts, cold_ready_ms)
    worker = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
    try:
        index = 0
        for repetition in range(REPETITIONS):
            for case_id, operator, arguments, port in CASES:
                record = run_attempt(worker, pool, index, repetition, case_id, operator, arguments, port)
                record["size"] = size
                attempts.append(record)
                emit(record)
                index += 1
                if pool.health()["status"] == "unavailable":
                    emit({"event": "stopped", "size": size, "health": pool.health()})
                    break
            else:
                continue
            break
    finally:
        emit({"event": "close", "size": size, "health": pool.health(), "slots": pool.slots()})
        pool.close()
    return summarize(size, attempts, cold_ready_ms)


def main():
    output = Path(sys.argv[1])
    summary = {"fixture_sha256": GATES["fixture_sha256"], "gates": GATES["rules"]}
    with output.open("w", encoding="utf-8") as handle:
        def emit(record):
            handle.write(json.dumps(record, default=str) + "\n")
            handle.flush()

        for size in (1, 2):
            summary[f"n{size}"] = run_size(size, emit)
    print(json.dumps(summary, indent=2, default=str))


if __name__ == "__main__":
    main()
