"""Measure cold ready time and query real Engine identity through a warmed kernel."""

from __future__ import annotations

import argparse
import base64
import importlib.metadata
import json
import platform
import subprocess
import sys
import time

import httpx
from wolframclient.deserializers import binary_deserialize
from wolframclient.language.expression import WLSymbol
from wolframclient.serializers import export


def docker(*args: str) -> str:
    return subprocess.run(["docker", *args], check=True, capture_output=True, text=True).stdout.strip()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", default="minerva-v21-baseline:c472d11")
    parser.add_argument("--license-dir", required=True)
    parser.add_argument("--name", default="minerva-v21-environment-probe")
    parser.add_argument("--port", type=int, default=8101)
    parser.add_argument("--size", type=int, choices=(1, 2), default=1)
    args = parser.parse_args()
    base_url = f"http://127.0.0.1:{args.port}"
    started = time.monotonic()
    docker("run", "-d", "--rm", "--name", args.name, "--platform", "linux/amd64",
           "--user", "999:999", "--cpus", "2", "--memory", "4g", "--pids-limit", "128",
           "--security-opt", "no-new-privileges:true", "-e", f"WOLFRAM_POOL_SIZE={args.size}",
           "-v", f"{args.license_dir}:/home/wolframengine/.WolframEngine/Licensing:ro",
           "-p", f"127.0.0.1:{args.port}:8088", args.image)
    try:
        while True:
            if time.monotonic() - started > 240:
                raise TimeoutError("cold ready exceeded 240 seconds")
            try:
                health = httpx.get(f"{base_url}/health", timeout=1)
                if health.status_code == 200 and health.json() == {"capacity": args.size, "ready": args.size, "replenishing": 0}:
                    break
            except (httpx.HTTPError, json.JSONDecodeError):
                pass
            time.sleep(0.2)
        cold_ready_ms = (time.monotonic() - started) * 1000
        expression = WLSymbol("System`List")(
            WLSymbol("System`$Version"), WLSymbol("System`$SystemID"))
        payload = export(expression, target_format="wxf")
        response = httpx.post(f"{base_url}/eval", json={
            "protocol_version": "minerva.runtime/2", "wxf_base64": base64.b64encode(payload).decode(),
            "wall_clock_sec": 120, "max_output_bytes": 1_048_576,
        }, timeout=150)
        response.raise_for_status()
        body = response.json()
        held = binary_deserialize(base64.b64decode(body["wxf_base64"]))
        pair = held.args[0]
        if len(pair) != 2 or str(pair[0]) != body["engine_version"]:
            raise RuntimeError("kernel identity probe was not from the warmed pool")
        result = {
            "image": args.image, "image_id": docker("image", "inspect", args.image, "--format", "{{.Id}}"),
            "size": args.size,
            "cold_ready_ms": cold_ready_ms,
            "engine_version": pair[0], "system_id": pair[1],
            "python_version_host": sys.version.split()[0], "host_platform": platform.platform(),
            "client_packages": {name: importlib.metadata.version(name) for name in
                                ("wolframclient", "pydantic", "fastapi", "uvicorn", "httpx")},
            "container_python_version": docker("exec", args.name, "python3", "--version"),
            "container_platform": docker("image", "inspect", args.image, "--format", "{{.Os}}/{{.Architecture}}"),
        }
        print(json.dumps(result, indent=2, sort_keys=True), flush=True)
    finally:
        docker("stop", "--time", "5", args.name)


if __name__ == "__main__":
    main()
