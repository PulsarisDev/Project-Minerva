"""1000-task reuse soak on one real kernel.

The sequence is the frozen benchmark fixture order, cycled until 1002 executions
(334 complete cycles, at least 1000). Fixture SHA-256 is
907542a39eff209aed89987fb2a3bb8d15a427e512f3fb9090b6768898ad47db.
The three cases are translated to compute-request/1 with the same mathematics
and no added assumptions. Capacity is 1 so the trend belongs to one process.
The pool is not restarted during the sequence.

Writes one JSON object per line to the path given as argv[1].
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from wolframclient.language import wl

from minerva.compute.adapters import adapt_public_request
from minerva.compute.models import EngineEnvironment
from minerva.registry import load_registry
from minerva.runtime.reuse_pool import create_kernel_pool
from minerva.runtime.wolfram_kernel import WolframKernel
from minerva.worker.standalone import ExecutionContext, StandaloneWorker

ENV = EngineEnvironment(
    engine_version="15.0.0 for Linux x86 (64-bit) (May 26, 2026)",
    system_id="Linux-x86-64",
)
REGISTRY = load_registry("/opt/minerva/backend/registry/operators.yaml")
CYCLES = 334
SYMBOL = {"sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"}}
CASES = [
    (
        "simplify_small",
        "algebra.simplify",
        {"expression": {"call": "add", "args": [{"sym": "sym_x"}, {"sym": "sym_x"}]}},
        "result",
    ),
    (
        "differentiate_small",
        "calculus.differentiate",
        {"expression": {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "3"}]}, "variable": "sym_x"},
        "derivative",
    ),
    (
        "series_small",
        "calculus.series",
        {
            "expression": {"call": "exp", "args": [{"sym": "sym_x"}]},
            "variable": "sym_x",
            "point": {"int": "0"},
            "max_power": 2,
        },
        "series",
    ),
]


def request_body(operator, arguments, port):
    return {
        "schema_version": "minerva.compute-request/1",
        "operator": {"id": operator, "version": "1"},
        "symbols": SYMBOL,
        "assumptions": [],
        "arguments": arguments,
        "publish": {"ports": [port]},
    }


def rss_kb(pid):
    if pid is None:
        return None
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except OSError:
        return None
    return None


def probe(pool):
    slot = pool.slots()[0]
    if slot["state"] != "ready":
        return {"slot_state": slot["state"], "pid": slot["pid"], "rss_kb": rss_kb(slot["pid"])}
    kernel = pool._slots[0].kernel
    try:
        stats = kernel.session.evaluate(wl.Association([
            wl.Rule("minerva_names", wl.Length(wl.Names("Minerva`*"))),
            wl.Rule("minerva_contexts", wl.Length(wl.Contexts("Minerva`*"))),
            wl.Rule("global_names", wl.Length(wl.Names("Global`*"))),
            wl.Rule("global_helpers", wl.Length(wl.Names("Global`md*"))),
            wl.Rule("memory_in_use", wl.MemoryInUse()),
        ]))
    except Exception as exc:
        return {"slot_state": slot["state"], "pid": slot["pid"], "rss_kb": rss_kb(slot["pid"]),
                "probe_error": str(exc)[:300]}
    values = dict(stats) if not isinstance(stats, dict) else stats
    return {
        "slot_state": slot["state"],
        "pid": slot["pid"],
        "rss_kb": rss_kb(slot["pid"]),
        "minerva_names": int(values.get("minerva_names", -1)),
        "minerva_contexts": int(values.get("minerva_contexts", -1)),
        "global_names": int(values.get("global_names", -1)),
        "global_helpers": int(values.get("global_helpers", -1)),
        "memory_in_use": int(values.get("memory_in_use", -1)),
    }


def run_one(worker, pool, index, case_id, operator, arguments, port):
    started = time.monotonic()
    body = request_body(operator, arguments, port)
    prepared = worker.prepare(adapt_public_request(body, request_id=f"{case_id}-{index}"))
    if prepared.status != "ready" or prepared.manifest is None:
        return {
            "index": index, "case_id": case_id, "prepare": prepared.status,
            "elapsed_ms": (time.monotonic() - started) * 1000,
            "health": pool.health(),
        }
    outcome = worker.execute(prepared.manifest, ExecutionContext(request_id=f"{case_id}-{index}"))
    slot = pool.slots()[0]
    return {
        "index": index, "case_id": case_id, "prepare": "ready",
        "execution_status": outcome.execution_status,
        "error": outcome.error.code if outcome.error else None,
        "elapsed_ms": (time.monotonic() - started) * 1000,
        "pid": slot["pid"], "slot_state": slot["state"],
    }


def main():
    output = Path(sys.argv[1])
    pool = create_kernel_pool(WolframKernel, size=1, environment=ENV)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8") as handle:
        def emit(record):
            handle.write(json.dumps(record, default=str) + "\n")
            handle.flush()
            print(json.dumps(record, default=str), flush=True)

        pool.start()
        deadline = time.monotonic() + 180
        health = pool.health()
        while time.monotonic() < deadline and health["ready"] < 1 and health["status"] != "unavailable":
            time.sleep(0.2)
            health = pool.health()
        emit({"event": "startup", "health": health, "pid": pool.slots()[0]["pid"]})
        if health["ready"] < 1:
            pool.close()
            return
        worker = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
        total = CYCLES * len(CASES)
        try:
            for index in range(total):
                case_id, operator, arguments, port = CASES[index % len(CASES)]
                record = run_one(worker, pool, index, case_id, operator, arguments, port)
                if index % 25 == 0 or index + 1 == total:
                    record["probe"] = probe(pool)
                emit(record)
                if pool.health()["status"] == "unavailable":
                    emit({"event": "stopped", "index": index, "health": pool.health()})
                    break
        finally:
            emit({"event": "close", "health": pool.health(), "slots": pool.slots()})
            pool.close()


if __name__ == "__main__":
    main()
