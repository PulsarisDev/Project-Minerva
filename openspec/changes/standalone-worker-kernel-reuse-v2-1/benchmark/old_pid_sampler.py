"""Sample kernel process IDs in an isolated baseline container.

The output is separate from request timings because the old /eval protocol does
not identify the kernel used by an individual request.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import time


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--container", required=True)
    parser.add_argument("--interval-sec", type=float, default=2.0)
    args = parser.parse_args()
    if args.interval_sec <= 0:
        parser.error("interval must be positive")
    while True:
        sampled_at_ns = time.time_ns()
        result = subprocess.run(
            ["docker", "top", args.container, "-eo", "pid,comm"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode:
            print(json.dumps({"sampled_at_ns": sampled_at_ns, "error": result.stderr.strip()[:300]}), flush=True)
            return
        rows = [line.split() for line in result.stdout.splitlines()[1:]]
        pids = [int(parts[0]) for parts in rows if len(parts) >= 2 and parts[1] == "WolframKernel"]
        print(json.dumps({"sampled_at_ns": sampled_at_ns, "kernel_pids": pids}), flush=True)
        time.sleep(args.interval_sec)


if __name__ == "__main__":
    main()
