"""Summarize pinned old baseline attempts without inventing unobserved stages."""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from pathlib import Path


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[math.ceil(len(ordered) * p) - 1]


def summarize(attempts_path: Path, pids_path: Path) -> dict:
    entries = [json.loads(line) for line in attempts_path.read_text().splitlines()]
    plans = [entry for entry in entries if entry.get("event") == "plan"]
    attempts = [entry for entry in entries if entry.get("event") == "attempt"]
    if len(plans) != 1 or len(attempts) != plans[0]["repetitions"] * len(plans[0]["case_ids"]):
        raise ValueError("incomplete baseline sample")
    successes = [entry for entry in attempts if entry["success"]]
    per_case = {}
    for case_id in plans[0]["case_ids"]:
        case = [entry for entry in attempts if entry["case_id"] == case_id]
        successful_times = [entry["elapsed_total_client_ms"] for entry in case if entry["success"]]
        per_case[case_id] = {
            "attempts": len(case), "successes": len(successful_times),
            "failure_statuses": dict(Counter(entry["execution_status"] for entry in case if not entry["success"])),
            "success_p50_ms": percentile(successful_times, 0.50),
            "success_p95_ms": percentile(successful_times, 0.95),
            "success_min_ms": min(successful_times) if successful_times else None,
            "success_max_ms": max(successful_times) if successful_times else None,
        }
    pid_samples = [json.loads(line) for line in pids_path.read_text().splitlines()]
    seen_pids = sorted({pid for sample in pid_samples for pid in sample.get("kernel_pids", [])})
    all_times = [entry["elapsed_total_client_ms"] for entry in attempts]
    successful_times = [entry["elapsed_total_client_ms"] for entry in successes]
    return {
        "fixture_sha256": plans[0]["fixture_sha256"],
        "repetitions": plans[0]["repetitions"],
        "attempts": len(attempts), "successes": len(successes),
        "failure_rate": (len(attempts) - len(successes)) / len(attempts),
        "success_p50_ms": percentile(successful_times, 0.5),
        "success_p95_ms": percentile(successful_times, 0.95),
        "all_attempt_p95_ms": percentile(all_times, 0.95),
        "sequential_success_throughput_per_s": len(successes) / (sum(all_times) / 1000),
        "kernel_pids_observed": seen_pids,
        "kernel_pid_samples": len(pid_samples),
        "per_case": per_case,
        "stage_observation": {
            "queue_ms": None, "evaluate_ms": None, "serialize_ms": None, "cleanup_ms": None,
            "reason": "old /eval returns one payload and has no stage timing or per-request PID fields",
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("attempts", type=Path)
    parser.add_argument("pids", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize(args.attempts, args.pids), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
