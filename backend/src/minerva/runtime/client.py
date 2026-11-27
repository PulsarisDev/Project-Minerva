import base64

import httpx

from minerva.runtime.pool import PoolError

PROTOCOL_VERSION = "minerva.runtime/2"


class HttpKernelRuntime:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    def evaluate(self, wxf: bytes, wall_clock_sec: int, max_output_bytes: int) -> dict:
        if not wxf.startswith(b"8:") or wxf.startswith(b"8C"):
            raise PoolError("wxf header must be uncompressed 8:")
        response = httpx.post(
            f"{self.base_url}/eval",
            json={
                "protocol_version": PROTOCOL_VERSION,
                "wxf_base64": base64.b64encode(wxf).decode("ascii"),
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
        if body.get("status") != "ok" or "display" in body:
            raise PoolError(body.get("error", "kernel exited"))
        return body
