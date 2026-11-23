import json

import httpx

from minerva.runtime.pool import PoolError


class HttpKernelRuntime:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    def evaluate(self, code: str, wall_clock_sec: int, max_output_bytes: int) -> dict:
        response = httpx.post(
            f"{self.base_url}/eval",
            json={
                "code": code,
                "wall_clock_sec": wall_clock_sec,
                "max_output_bytes": max_output_bytes,
            },
            timeout=wall_clock_sec + 30,
        )
        if response.status_code >= 500:
            detail = response.json().get("error", "kernel exited")
            raise PoolError(detail)
        response.raise_for_status()
        body = response.json()
        if body.get("status") != "ok":
            raise PoolError(body.get("error", "kernel exited"))
        return body


def parse_kernel_output(output: str) -> dict:
    return json.loads(output)
