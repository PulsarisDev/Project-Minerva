from pathlib import Path

import yaml
from pydantic import BaseModel, Field, ValidationError


class RegistryError(Exception):
    pass


class ArgumentSpec(BaseModel):
    name: str
    type: str
    required: bool
    description: str


class PortSpec(BaseModel):
    name: str
    kinds: list[str]
    relation: str


class ConditionContract(BaseModel):
    kind: str


class SeriesContract(BaseModel):
    admits: bool
    semantics: list[str] = Field(default_factory=list)
    operations: list[str] = Field(default_factory=list)


class VerificationSpec(BaseModel):
    mode: str
    method: str
    method_version: str
    evidence_kind: str
    scope: str


class NumericPolicySpec(BaseModel):
    default_arithmetic: str
    supported_arithmetic: list[str]
    supported_overrides: list[str]
    default_check_config: dict[str, str]


class OperatorSpec(BaseModel):
    id: str
    version: str
    description: str
    arguments: list[ArgumentSpec]
    ports: list[PortSpec]
    template: str
    conditions: ConditionContract
    series: SeriesContract
    verification: VerificationSpec
    numeric_policy: NumericPolicySpec
    engine_object_adapters: list[str] = Field(default_factory=list)


class Registry(BaseModel):
    operators: list[OperatorSpec] = Field(default_factory=list)

    def get(self, operator_id: str, version: str = "1") -> OperatorSpec:
        for operator in self.operators:
            if operator.id == operator_id and operator.version == version:
                return operator
        raise RegistryError(f"unknown operator: {operator_id}@{version}")


def load_registry(path: Path | str) -> Registry:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    entries = raw.get("operators", [])
    keys = [
        (entry.get("id"), str(entry.get("version")))
        for entry in entries
        if isinstance(entry, dict)
    ]
    duplicates = sorted({f"{name}@{version}" for name, version in keys if keys.count((name, version)) > 1})
    if duplicates:
        raise RegistryError(f"duplicate operator names: {', '.join(duplicates)}")
    try:
        registry = Registry.model_validate({"operators": entries})
    except ValidationError as exc:
        missing = "verification" if any("verification" in err["loc"] for err in exc.errors()) else "schema"
        raise RegistryError(f"invalid operator registry: {missing}") from exc
    return registry
