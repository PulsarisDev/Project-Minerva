"""n=1 acceptance against one real Wolfram kernel.

Run inside the compute image, with the backend mounted at /opt/minerva/backend
and the license available to uid 999. Prints one JSON object.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

from wolframclient.language import wl, wlexpr

from minerva.compute.adapters import adapt_public_request
from minerva.compute.manifest_io import load_manifest, save_manifest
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
POSITIVE = {"call": "gt", "args": [{"sym": "sym_x"}, {"int": "0"}]}
NEGATIVE = {"call": "lt", "args": [{"sym": "sym_x"}, {"int": "0"}]}


def wait_ready(pool, timeout=180):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        health = pool.health()
        if health["ready"] >= 1 or health["status"] == "unavailable":
            return health
        time.sleep(0.2)
    return pool.health()


def request(operator, arguments, port, assumptions, limits=None):
    body = {
        "schema_version": "minerva.compute-request/1",
        "operator": {"id": operator, "version": "1"},
        "symbols": {"sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"}},
        "assumptions": [assumptions],
        "arguments": arguments,
        "publish": {"ports": [port]},
    }
    if limits:
        body["limits"] = limits
    return body


def execute(worker, body, request_id):
    prepared = worker.prepare(adapt_public_request(body, request_id=request_id))
    if prepared.status != "ready" or prepared.manifest is None:
        return prepared.status, None, None
    outcome = worker.execute(prepared.manifest, ExecutionContext(request_id=request_id))
    return "ready", prepared.manifest, outcome


def public(outcome, port):
    if outcome is None:
        return None
    output = outcome.outputs.get(port)
    check = outcome.checks[0] if outcome.checks else None
    return {
        "execution_status": outcome.execution_status,
        "solver_outcome": outcome.solver_outcome,
        "error": outcome.error.code if outcome.error else None,
        "payload": output.payload if output else None,
        "validity": output.validity if output else None,
        "acceptance": output.acceptance.status if output else None,
        "check_status": check.status if check else None,
        "check_method": check.method if check else None,
        "evidence_kind": check.evidence_kind if check else None,
        "diagnostics": check.diagnostics if check else None,
        "helper_leak": "mdF" in json.dumps(output.payload) if output else None,
    }


def residue(pool):
    kernel = pool._slots[0].kernel
    names = kernel.session.evaluate(wl.Names("Minerva`*"))
    helpers = kernel.session.evaluate(wl.Names("Global`md*"))
    # wl.Symbol("Global`minervaStarted") is a Symbol expression, and ValueQ of that
    # expression is true even when the kernel symbol has no OwnValues.
    clock = kernel.session.evaluate(wlexpr("ValueQ[Global`minervaStarted]"))
    own = kernel.session.evaluate(wlexpr("ToString[OwnValues[Global`minervaStarted], InputForm]"))

    def texts(value):
        if value is None:
            return []
        return [str(item) for item in value]

    return {"minerva_contexts": texts(names), "global_helpers": texts(helpers),
            "global_task_clock": bool(clock), "global_task_clock_own_values": str(own)}


def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def main():
    record = {"capacity": 1}
    pool = create_kernel_pool(WolframKernel, size=1, environment=ENV)
    fresh_pool = None
    try:
        pool.start()
        record["startup_health"] = wait_ready(pool)
        if record["startup_health"]["ready"] < 1:
            return
        record["pid_initial"] = pool.slots()[0]["pid"]
        worker = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
        tasks = {
            "simplify_positive": request(
                "algebra.simplify",
                {"expression": {"call": "add", "args": [{"sym": "sym_x"}, {"sym": "sym_x"}]}},
                "result", POSITIVE,
            ),
            "derivative_cubic": request(
                "calculus.differentiate",
                {"expression": {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "3"}]}, "variable": "sym_x", "order": 1},
                "derivative", POSITIVE,
            ),
            "derivative_square": request(
                "calculus.differentiate",
                {"expression": {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "2"}]}, "variable": "sym_x", "order": 2},
                "derivative", NEGATIVE,
            ),
        }
        manifests = {}
        results = {}
        for name, body in tasks.items():
            status, manifest, outcome = execute(worker, body, name)
            port = body["publish"]["ports"][0]
            results[name] = {"prepare": status, **(public(outcome, port) or {})}
            manifests[name] = manifest
            results[name]["pid"] = pool.slots()[0]["pid"]
        record["tasks"] = results
        record["pid_after_tasks"] = pool.slots()[0]["pid"]
        record["reused_for_all_tasks"] = len({item["pid"] for item in results.values()}) == 1
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "manifest.json"
            save_manifest(path, manifests["derivative_cubic"])
            restored = load_manifest(path)
        replay = worker.execute(restored, ExecutionContext(request_id="replay", attempt_id="replay-1"))
        record["replay"] = public(replay, "derivative")
        record["replay"]["pid"] = pool.slots()[0]["pid"]
        record["replay_matches_reused_payload"] = record["replay"]["payload"] == results["derivative_cubic"]["payload"]
        record["residue_on_reused_kernel"] = residue(pool)
        timed_body = request(
            "calculus.differentiate",
            {"expression": {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "3"}]}, "variable": "sym_x", "order": 1},
            "derivative", POSITIVE, limits={"wall_time_ms": 1},
        )
        _, _, timed = execute(worker, timed_body, "timeout")
        record["timeout"] = public(timed, "derivative")
        record["pid_before_replacement"] = record["pid_after_tasks"]
        if record["timeout"]["execution_status"] == "timed_out":
            record["health_after_timeout"] = wait_ready(pool, timeout=30)
            if record["health_after_timeout"]["ready"] >= 1:
                record["pid_after_timeout"] = pool.slots()[0]["pid"]
                _, _, followed = execute(worker, tasks["simplify_positive"], "after-timeout")
                record["after_timeout"] = public(followed, "result")
                record["after_timeout"]["pid"] = pool.slots()[0]["pid"]
            else:
                _, _, followed = execute(worker, tasks["simplify_positive"], "after-timeout")
                record["after_timeout"] = public(followed, "result")
        old_pid = record["pid_initial"]
        pool.close()
        record["old_pid_alive_after_close"] = alive(old_pid)
        if record["old_pid_alive_after_close"]:
            return
        fresh_pool = create_kernel_pool(WolframKernel, size=1, environment=ENV)
        fresh_pool.start()
        fresh_health = wait_ready(fresh_pool)
        record["fresh_startup"] = fresh_health
        if fresh_health["ready"] < 1:
            return
        fresh_worker = StandaloneWorker(REGISTRY, environment=ENV, pool=fresh_pool)
        _, _, fresh = execute(fresh_worker, tasks["derivative_cubic"], "fresh")
        record["fresh"] = public(fresh, "derivative")
        record["fresh"]["pid"] = fresh_pool.slots()[0]["pid"]
        record["fresh_payload_matches_reused"] = record["fresh"]["payload"] == results["derivative_cubic"]["payload"]
        record["fresh_pid_differs"] = record["fresh"]["pid"] != record["pid_initial"]
        fresh_pid = record["fresh"]["pid"]
        fresh_pool.close()
        record["fresh_pid_alive_after_close"] = alive(fresh_pid)
    finally:
        print(json.dumps(record, indent=2, default=str))


if __name__ == "__main__":
    main()
