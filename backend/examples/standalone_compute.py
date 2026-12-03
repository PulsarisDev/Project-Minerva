"""Prepare, save, and execute one computation without Session or PostgreSQL.

Run from the backend directory:

    .venv/bin/python examples/standalone_compute.py
"""

from __future__ import annotations

import base64
import sys
import tempfile
from pathlib import Path

from wolframclient.language import wl
from wolframclient.serializers import export

from minerva.compute.adapters import adapt_public_request
from minerva.compute.manifest_io import load_manifest, save_manifest
from minerva.compute.models import EngineEnvironment
from minerva.ir.wxf_reader import read_wxf, symbol_full
from minerva.registry import load_registry
from minerva.worker.standalone import ExecutionContext, StandaloneWorker

ENV = EngineEnvironment(engine_version="example", system_id="example")
REGISTRY = load_registry(Path(__file__).resolve().parents[1] / "registry" / "operators.yaml")


class ExamplePool:
    def __init__(self, result: bytes) -> None:
        self.result = result

    def evaluate(self, payload: bytes, **options):
        del payload
        parsed = options["validator"](self.result)
        return {"wxf": self.result, "parsed": parsed, "environment": ENV, "timings_ms": {"evaluate": 1}}


def main() -> None:
    if "minerva.harness" in sys.modules or "psycopg" in sys.modules:
        raise SystemExit("standalone example imported a database client")
    request = {
        "schema_version": "minerva.compute-request/1",
        "operator": {"id": "algebra.simplify", "version": "1"},
        "symbols": {"sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"}},
        "assumptions": [{"call": "gt", "args": [{"sym": "sym_x"}, {"int": "0"}]}],
        "arguments": {"expression": {"sym": "sym_x"}},
        "publish": {"ports": ["result"]},
    }
    prepared = StandaloneWorker(REGISTRY, environment=ENV).prepare(
        adapt_public_request(request, request_id="example-1"),
    )
    if prepared.status != "ready" or prepared.manifest is None:
        raise SystemExit(f"prepare failed: {prepared}")
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "manifest.json"
        save_manifest(path, prepared.manifest)
        restored = load_manifest(path)
    unknown = export(wl.HoldComplete(wl.Association(
        wl.Rule("execution", "succeeded"), wl.Rule("solver", "computed"),
        wl.Rule("ports", wl.Association(wl.Rule("result", wl.Association(
            wl.Rule("kind", "expression"), wl.Rule("relation", "equivalent"),
            wl.Rule("value", wl.Root(2, 3)), wl.Rule("series_semantics", wl.Null),
            wl.Rule("generated_conditions", wl.List()),
        )))),
        wl.Rule("checks", wl.List(wl.Association(
            wl.Rule("method", "symbolic_identity"), wl.Rule("method_version", "1"),
            wl.Rule("status", "passed"), wl.Rule("evidence_kind", "symbolic"),
            wl.Rule("scope", "algebra.simplify"),
        ))),
        wl.Rule("conditions", wl.Association(wl.Rule("generated", "satisfiable"))),
    )), target_format="wxf")
    outcome = StandaloneWorker(REGISTRY, environment=ENV, pool=ExamplePool(unknown)).execute(
        restored, ExecutionContext(request_id="example-1", attempt_id="local-attempt"),
    )
    output = outcome.outputs["result"]
    stored = base64.b64decode(output.raw_wxf_base64 or "")
    if symbol_full(read_wxf(stored).head) != "System`Root":
        raise SystemExit("unknown object WXF was not readable after execution")
    if output.validity != request["assumptions"]:
        raise SystemExit(f"assumptions were not readable: {output.validity}")
    if "S:sym_x" not in output.symbol_map or "input_object_ids" not in output.provenance:
        raise SystemExit("source fields were not readable")
    print("execution_status", outcome.execution_status)
    print("payload", output.payload)
    print("validity", output.validity)
    print("symbol", output.symbol_map["S:sym_x"])
    print("provenance", output.provenance)
    print("unknown_head", symbol_full(read_wxf(stored).head))


if __name__ == "__main__":
    main()
