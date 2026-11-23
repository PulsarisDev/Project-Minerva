import json
from typing import Any, Protocol

from minerva.harness import Harness
from minerva.ir import IRError, emit, parse_task
from minerva.runtime.pool import PoolError
from minerva.worker.programs import build_program
from minerva.registry import Registry


class Runtime(Protocol):
    def evaluate(self, code: str, wall_clock_sec: int, max_output_bytes: int) -> dict:
        ...


class Worker:
    def __init__(self, registry: Registry, harness: Harness, runtime: Runtime) -> None:
        self.registry = registry
        self.harness = harness
        self.runtime = runtime

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            task = parse_task(payload, self.registry)
        except IRError as exc:
            if "insufficient_parameters" in str(exc):
                return {"status": "insufficient_parameters", "committed": False}
            raise
        assumptions: list[str] = []
        definitions: list[str] = []
        resolved: dict[str, str] = {}
        validity: list[Any] = []
        dependencies: list[str] = []
        if task.session_id:
            validity = list(self.harness.active_assumptions(task.session_id))
            assumptions = [_wolfram(item) for item in validity]
            for ref in task.references().values():
                record = self.harness.resolve(task.session_id, ref, require_verified=True)
                dependencies.append(ref)
                if record.kind == "function_def":
                    args = ", ".join(f"{name}_" for name in record.payload["args"])
                    call = ", ".join(record.payload["args"])
                    definitions.append(f"{record.payload['name']}[{args}] := {emit(record.payload['body'])}")
                    resolved[ref] = f"{record.payload['name']}[{call}]"
                else:
                    resolved[ref] = record.payload["wolfram"]
        try:
            result = self.runtime.evaluate(
                build_program(task, assumptions=assumptions, definitions=definitions, resolved=resolved),
                wall_clock_sec=120,
                max_output_bytes=1048576,
            )
        except PoolError:
            return {"status": "failed", "committed": False}
        parsed = json.loads(result["output"])
        status = parsed["status"]
        if task.session_id and task.save_as:
            self.harness.commit_record(
                task.session_id,
                ref=task.save_as,
                kind="expression",
                payload={"wolfram": parsed.get("value")},
                status=status,
                validity=validity,
                provenance={"operator": task.operator},
                operator=task.operator,
                dependencies=dependencies,
            )
        return {"status": status, "value": parsed.get("value"), "committed": bool(task.session_id and task.save_as)}


def _wolfram(value: Any) -> str:
    if isinstance(value, str):
        return value
    return emit(value)
