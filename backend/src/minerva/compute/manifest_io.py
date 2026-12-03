"""Save and load trusted immutable execution manifests as JSON."""

from __future__ import annotations

from pathlib import Path

from minerva.compute.canonical import manifest_hash
from minerva.compute.models import ExecutionManifest
from minerva.ir.canonical import CanonicalError, jcs_dumps, parse_json_document


MAX_MANIFEST_BYTES = 16_777_216


def save_manifest(path: str | Path, manifest: ExecutionManifest) -> None:
    if manifest_hash(manifest) != manifest.manifest_hash:
        raise ValueError("manifest hash mismatch")
    encoded = jcs_dumps(manifest.model_dump(mode="json")).encode("utf-8")
    if len(encoded) > MAX_MANIFEST_BYTES:
        raise ValueError("manifest exceeds byte limit")
    Path(path).write_bytes(encoded)


def load_manifest(path: str | Path) -> ExecutionManifest:
    destination = Path(path)
    if destination.stat().st_size > MAX_MANIFEST_BYTES:
        raise ValueError("manifest exceeds byte limit")
    try:
        raw = parse_json_document(destination.read_text(encoding="utf-8"), max_bytes=MAX_MANIFEST_BYTES)
        manifest = ExecutionManifest.model_validate(raw)
    except CanonicalError as exc:
        raise ValueError(str(exc)) from exc
    if manifest_hash(manifest) != manifest.manifest_hash:
        raise ValueError("manifest hash mismatch")
    return manifest
