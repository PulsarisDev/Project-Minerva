"""Versioned identities for compute requests and complete Manifests."""

from __future__ import annotations

from typing import Any

from minerva.compute.models import ComputeRequest, ExecutionManifest
from minerva.ir.canonical import jcs_dumps, sha256_text

DEFAULTS_VERSION = "minerva.defaults/3"
DEFAULT_LIMITS = {
    "wall_time_ms": 120_000,
    "output_bytes": 1_048_576,
    "condition_total_ms": 15_000,
    "condition_query_ms": 5_000,
}


def canonical_request(raw: dict[str, Any] | ComputeRequest) -> dict[str, Any]:
    request = raw if isinstance(raw, ComputeRequest) else ComputeRequest.model_validate(raw)
    result = request.model_dump(mode="json")
    limits = result["limits"]
    for name, value in DEFAULT_LIMITS.items():
        if limits[name] is None:
            limits[name] = value
    if request.limits.condition_total_ms is None:
        limits["condition_total_ms"] = min(limits["condition_total_ms"], limits["wall_time_ms"])
    if request.limits.condition_query_ms is None:
        limits["condition_query_ms"] = min(limits["condition_query_ms"], limits["condition_total_ms"])
    return {"defaults_version": DEFAULTS_VERSION, "request": result}


def compute_request_hash(raw: dict[str, Any] | ComputeRequest) -> str:
    return sha256_text(jcs_dumps(canonical_request(raw)))


def manifest_hash(raw: dict[str, Any] | ExecutionManifest) -> str:
    material = raw.model_dump(mode="json") if isinstance(raw, ExecutionManifest) else dict(raw)
    material.pop("manifest_hash", None)
    return sha256_text(jcs_dumps(material))
