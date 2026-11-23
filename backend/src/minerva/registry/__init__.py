from pathlib import Path

import yaml
from pydantic import BaseModel, Field, ValidationError


class RegistryError(Exception):
    pass


class ParameterSpec(BaseModel):
    name: str
    type: str
    required: bool
    description: str


class VerificationSpec(BaseModel):
    mode: str


class OperatorSpec(BaseModel):
    name: str
    description: str
    parameters: list[ParameterSpec]
    template: str
    verification: VerificationSpec


class Registry(BaseModel):
    operators: list[OperatorSpec] = Field(default_factory=list)

    def get(self, name: str) -> OperatorSpec:
        for operator in self.operators:
            if operator.name == name:
                return operator
        raise RegistryError(f"unknown operator: {name}")


def load_registry(path: Path | str) -> Registry:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    entries = raw.get("operators", [])
    names = [entry.get("name") for entry in entries if isinstance(entry, dict)]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise RegistryError(f"duplicate operator names: {', '.join(duplicates)}")
    try:
        return Registry.model_validate({"operators": entries})
    except ValidationError as exc:
        missing = "verification" if any("verification" in err["loc"] for err in exc.errors()) else "schema"
        raise RegistryError(f"invalid operator registry: {missing}") from exc
