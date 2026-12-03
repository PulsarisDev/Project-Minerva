"""n=2 acceptance against two real Wolfram kernels.

Run inside the compute image. Prints one JSON object. WolframKernel samples are
processes whose command line contains the kernel binary, not the license user name.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from wolframclient.language import wl
from wolframclient.serializers import export

from minerva.compute.models import EngineEnvironment
from minerva.runtime.reuse_pool import PoolFault, create_kernel_pool
from minerva.runtime.wolfram_kernel import WolframKernel

ENV = EngineEnvironment(
    engine_version="15.0.0 for Linux x86 (64-bit) (May 26, 2026)",
    system_id="Linux-x86-64",
)
SCOPE_A = "Minerva`Task" + "a" * 32 + "`"
SCOPE_B = "Minerva`Task" + "b" * 32 + "`"
PAUSE = export(wl.CompoundExpression(wl.Pause(1.2), 2), target_format="wxf")
QUICK = export(2, target_format="wxf")
LONG = export(wl.CompoundExpression(wl.Pause(4), 3), target_format="wxf")
ME = os.getpid()


def kernel_rows():
    rows = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            command = (entry / "cmdline").read_bytes().replace(b"\x00", b" ")
            fields = (entry / "stat").read_text().split()
        except OSError:
            continue
        # Also matches the WolframKernel shell launcher and `readlink -e .../WolframKernel`.
        # Those are startup children of one slot, not extra pool kernels. Direct children of
        # this process are the slots; peak_direct is that count.
        if b"/WolframKernel" not in command:
            continue
        rows.append({"pid": int(entry.name), "ppid": int(fields[3])})
    return rows


class Sampler:
    def __init__(self):
        self.changes = []
        self.peak_all = 0
        self.peak_direct = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._seen = None

    def _run(self):
        while not self._stop.is_set():
            rows = kernel_rows()
            direct = sum(row["ppid"] == ME for row in rows)
            self.peak_all = max(self.peak_all, len(rows))
            self.peak_direct = max(self.peak_direct, direct)
            signature = tuple(sorted((row["pid"], row["ppid"]) for row in rows))
            if signature != self._seen:
                self._seen = signature
                if len(self.changes) < 40:
                    self.changes.append({"t": round(time.monotonic(), 3), "rows": rows})
            self._stop.wait(0.05)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_args):
        self._stop.set()
        self._thread.join(1)

    def summary(self):
        return {
            "peak_all": self.peak_all,
            "peak_direct": self.peak_direct,
            "changes": self.changes,
        }


def wait_health(pool, predicate, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        health = pool.health()
        if predicate(health):
            return health
        time.sleep(0.1)
    return pool.health()


def evaluate(pool, payload, scope, wall_ms):
    started = time.monotonic()
    try:
        result = pool.evaluate(
            payload, wall_time_ms=wall_ms, max_output_bytes=100_000,
            scope=scope, validator=lambda raw: raw, cancellation=None,
        )
    except PoolFault as exc:
        return {
            "ok": False, "error": exc.code, "started": started, "ended": time.monotonic(),
        }
    timings = result["timings_ms"]
    begin = started + timings["queue"] / 1000
    return {
        "ok": True, "pid": result["pid"], "reused": result["reused"],
        "timings_ms": timings, "eval_begin": begin,
        "eval_end": begin + timings["evaluate"] / 1000,
        "started": started, "ended": time.monotonic(),
    }


def overlaps(left, right):
    if not (left.get("ok") and right.get("ok")):
        return False
    return left["eval_begin"] < right["eval_end"] and right["eval_begin"] < left["eval_end"]


def main():
    record = {"capacity": 2, "python_pid": ME}
    pool = create_kernel_pool(WolframKernel, size=2, environment=ENV)
    try:
        with Sampler() as startup:
            pool.start()
            record["startup_health"] = wait_health(
                pool, lambda health: health["ready"] == 2 or health["status"] == "unavailable", 180,
            )
        record["startup_processes"] = startup.summary()
        if record["startup_health"]["ready"] != 2:
            return
        barrier = threading.Barrier(2)
        outcomes = {}

        def run(name, scope):
            barrier.wait(30)
            outcomes[name] = evaluate(pool, PAUSE, scope, 20_000)

        with Sampler() as during:
            threads = [
                threading.Thread(target=run, args=("a", SCOPE_A)),
                threading.Thread(target=run, args=("b", SCOPE_B)),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(40)
        record["concurrent"] = outcomes
        record["eval_intervals_overlap"] = overlaps(outcomes.get("a", {}), outcomes.get("b", {}))
        record["distinct_pids"] = len({item.get("pid") for item in outcomes.values() if item.get("pid")}) == 2
        record["overlap_processes"] = during.summary()
        record["after_overlap_health"] = pool.health()
        fault = {}
        survivor = {}

        def fail_one():
            fault.update(evaluate(pool, LONG, SCOPE_A, 800))

        def keep_serving():
            deadline = time.monotonic() + 15
            while pool.health()["busy"] < 1 and time.monotonic() < deadline:
                time.sleep(0.02)
            survivor.update(evaluate(pool, QUICK, SCOPE_B, 20_000))

        with Sampler() as recovery:
            left = threading.Thread(target=fail_one)
            right = threading.Thread(target=keep_serving)
            left.start()
            right.start()
            left.join(30)
            right.join(30)
            record["recovery_settled"] = wait_health(
                pool,
                lambda health: health["replenishing"] == 0 and health["busy"] == 0 and health["cleaning"] == 0,
                150,
            )
        record["fault"] = fault
        record["survivor"] = survivor
        record["recovery_processes"] = recovery.summary()
        record["slots_after_recovery"] = pool.slots()
    finally:
        try:
            pool.close()
        except Exception as exc:
            record["close_error"] = str(exc)
        record["processes_after_close"] = kernel_rows()
        timeout_pool = create_kernel_pool(
            WolframKernel, size=2, environment=ENV,
            startup_timeout_ms=1_500, retry_interval_ms=0,
        )
        try:
            with Sampler() as late:
                timeout_pool.start()
                record["startup_timeout_health"] = wait_health(
                    timeout_pool,
                    lambda health: health["replenishing"] == 0 and health["status"] in {"unavailable", "degraded"},
                    30,
                )
                deadline = time.monotonic() + 150
                while time.monotonic() < deadline and kernel_rows():
                    time.sleep(0.2)
                record["startup_timeout_final_health"] = timeout_pool.health()
                record["startup_timeout_events"] = timeout_pool.diagnostics()[-15:]
            record["startup_timeout_processes"] = late.summary()
        finally:
            try:
                timeout_pool.close()
            except Exception as exc:
                record["timeout_close_error"] = str(exc)
            record["processes_after_timeout_close"] = kernel_rows()
        peaks = [
            record.get("startup_processes", {}).get("peak_all", 0),
            record.get("overlap_processes", {}).get("peak_all", 0),
            record.get("recovery_processes", {}).get("peak_all", 0),
            record.get("startup_timeout_processes", {}).get("peak_all", 0),
        ]
        record["peak_kernel_processes"] = max(peaks)
        record["peak_never_exceeded_capacity"] = record["peak_kernel_processes"] <= 2
        print(json.dumps(record, indent=2, default=str))


if __name__ == "__main__":
    main()
