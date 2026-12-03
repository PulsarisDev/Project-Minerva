"""Closed versioned DTOs for standalone compute.

Mathematical AST and payload nodes are JSON values here. Their operator-specific
validation belongs to the input adapter, before a Manifest can be prepared.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from minerva.ir.models import TaskRequest


Digest = str


class ClosedModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class OperatorRef(ClosedModel):
    id: str = Field(min_length=1)
    version: str = Field(min_length=1)


class PublishSpec(ClosedModel):
    ports: list[str] = Field(min_length=1)


class EvaluationSpec(ClosedModel):
    arithmetic: Literal["exact", "approximate"] = "exact"
    working_precision: int | None = None
    tolerance: str | None = None
    seed: int | None = None


class PolicySpec(ClosedModel):
    input_validity: Literal["require_implied", "narrow_scope"] = "require_implied"
    assumption_consistency: Literal["require_satisfiable"] = "require_satisfiable"
    generated_conditions: Literal["preserve"] = "preserve"


class LimitSpec(ClosedModel):
    wall_time_ms: int | None = None
    output_bytes: int | None = None
    condition_total_ms: int | None = None
    condition_query_ms: int | None = None


class InputDefinition(ClosedModel):
    kind: str = Field(min_length=1)
    type: dict[str, JsonValue] = Field(default_factory=dict)
    payload: JsonValue
    validity: list[JsonValue] = Field(default_factory=list)
    relation: JsonValue | None = None
    series_semantics: str | None = None
    reconstruction: list[str] = Field(default_factory=list)
    defines_symbol: str | None = None


class ComputeRequest(ClosedModel):
    schema_version: Literal["minerva.compute-request/1"]
    operator: OperatorRef
    symbols: dict[str, dict[str, JsonValue]] = Field(default_factory=dict)
    assumptions: list[JsonValue] = Field(default_factory=list)
    inputs: dict[str, InputDefinition] = Field(default_factory=dict)
    definitions: dict[str, InputDefinition] = Field(default_factory=dict)
    arguments: dict[str, JsonValue]
    publish: PublishSpec
    evaluation: EvaluationSpec = Field(default_factory=EvaluationSpec)
    policies: PolicySpec = Field(default_factory=PolicySpec)
    limits: LimitSpec = Field(default_factory=LimitSpec)


ErrorCode = Literal[
    "malformed_json", "duplicate_key", "request_too_large", "validation_failed",
    "unsupported_configuration", "manifest_invalid", "replay_incompatible",
    "queue_full", "queue_timeout", "pool_unavailable", "execution_timeout",
    "kernel_failed", "protocol_error", "internal_error", "output_limit_exceeded",
    "cancelled", "cleanup_failed", "cleanup_timeout", "termination_unconfirmed",
]
ErrorStage = Literal[
    "validation", "preparation", "queue", "execution", "serialization",
    "cleanup", "termination", "replay",
]


class ErrorInfo(ClosedModel):
    code: ErrorCode
    stage: ErrorStage
    reason_code: str | None = None
    message: str = Field(max_length=500)
    field: str | None = None


class Correlation(ClosedModel):
    request_id: str = Field(min_length=1)
    task_id: str | None = None
    session_id: str | None = None
    context_revision: int | None = None


class ExecutionContextData(ClosedModel):
    symbols: dict[str, dict[str, JsonValue]]
    shared_assumptions: list[JsonValue]
    local_assumptions: list[JsonValue]


class ObjectRef(ClosedModel):
    object_id: str = Field(min_length=1)
    record_hash: Digest = Field(pattern=r"^[0-9a-f]{64}$")


class Claim(ClosedModel):
    claim_id: str = Field(min_length=1)
    proposition: JsonValue
    assumptions: list[JsonValue]
    evidence_kind: str
    scope: str
    depends_on: list[str]
    independent_check_refs: list[str]


class EvidenceSummary(ClosedModel):
    basis: str
    acceptance_status: str
    policy_version: str
    claims: list[Claim]
    check_refs: list[str]


class FrozenInput(ClosedModel):
    object_id: str = Field(min_length=1)
    record_hash: Digest = Field(pattern=r"^[0-9a-f]{64}$")
    payload_hash: Digest = Field(pattern=r"^[0-9a-f]{64}$")
    kind: str = Field(min_length=1)
    type: dict[str, JsonValue]
    payload: JsonValue
    validity: list[JsonValue]
    relation: JsonValue | None
    series_semantics: str | None
    defines_symbol: str | None
    role: Literal["premise", "verification_subject"]
    origin: Literal["input_definition", "declared_assumption", "verified_record"]
    symbol_map: dict[str, str]
    reconstruction: list[ObjectRef]
    provenance: dict[str, JsonValue]
    evidence: EvidenceSummary | None
    raw_wxf_base64: str | None = None


class ExecutionInput(ClosedModel):
    schema_version: Literal["minerva.execution-input/1"]
    request_hash: Digest = Field(pattern=r"^[0-9a-f]{64}$")
    source_request: ComputeRequest | TaskRequest
    correlation: Correlation
    context: ExecutionContextData
    operator: OperatorRef
    arguments: dict[str, JsonValue]
    publish: PublishSpec
    evaluation: EvaluationSpec
    policies: PolicySpec
    limits: LimitSpec
    inputs: dict[str, FrozenInput]
    reconstruction: dict[str, FrozenInput]


class EffectiveLimits(ClosedModel):
    wall_time_ms: int = Field(gt=0)
    output_bytes: int = Field(gt=0)
    condition_total_ms: int = Field(gt=0)
    condition_query_ms: int = Field(gt=0)


class NumericPolicy(ClosedModel):
    arithmetic: Literal["exact", "approximate"]
    working_precision: int | None
    tolerance: str | None
    seed: int | None
    check_config: dict[str, JsonValue]


class ContractVersions(ClosedModel):
    runtime: Literal["minerva.runtime/3"]
    operator_id: str
    operator_version: str
    operator_digest: Digest = Field(pattern=r"^[0-9a-f]{64}$")
    compiler: Literal["minerva.compiler/3"]
    compiler_digest: Digest = Field(pattern=r"^[0-9a-f]{64}$")
    parser: Literal["minerva.parser/3"]
    parser_digest: Digest = Field(pattern=r"^[0-9a-f]{64}$")
    verification_method: str
    verification_version: str
    verification_digest: Digest = Field(pattern=r"^[0-9a-f]{64}$")
    acceptance: Literal["minerva.acceptance/1"]
    canonicalization: Literal["minerva.jcs/1"]
    defaults: Literal["minerva.defaults/3"]


class EngineEnvironment(ClosedModel):
    engine_version: str = Field(min_length=1)
    system_id: str = Field(min_length=1)


class ExecutionManifest(ClosedModel):
    schema_version: Literal["minerva.manifest/1"]
    manifest_hash: Digest = Field(pattern=r"^[0-9a-f]{64}$")
    execution_input: ExecutionInput
    effective_limits: EffectiveLimits
    numeric_policy: NumericPolicy
    contracts: ContractVersions
    environment: EngineEnvironment
    scope: str = Field(pattern=r"^Minerva`Task[0-9a-f]{32}`$")
    symbol_map: dict[str, str]
    generated_parameter_rules: dict[str, JsonValue]
    obligations: dict[str, JsonValue]
    program_wxf_base64: str = Field(min_length=1)


class CheckSubject(ClosedModel):
    object_id: str
    record_hash: Digest = Field(pattern=r"^[0-9a-f]{64}$")
    role: str


class CheckRecord(ClosedModel):
    check_id: str
    method: str
    method_version: str
    proposition: JsonValue
    assumptions: list[JsonValue]
    status: str
    evidence_kind: str
    scope: str
    numeric_config: dict[str, JsonValue]
    subjects: list[CheckSubject]
    diagnostics: list[JsonValue]


class Acceptance(ClosedModel):
    status: str
    basis: str
    policy_version: Literal["minerva.acceptance/1"]
    check_ids: list[str]


class OutputRecord(ClosedModel):
    object_id: str
    kind: str
    type: dict[str, JsonValue]
    payload: JsonValue
    raw_wxf_base64: str | None
    payload_hash: Digest = Field(pattern=r"^[0-9a-f]{64}$")
    record_hash: Digest = Field(pattern=r"^[0-9a-f]{64}$")
    validity: list[JsonValue]
    relation: JsonValue | None
    series_semantics: str | None
    symbol_map: dict[str, str]
    reconstruction: list[ObjectRef]
    provenance: dict[str, JsonValue]
    acceptance: Acceptance

    @model_validator(mode="after")
    def engine_object_has_raw_wxf(self) -> "OutputRecord":
        if self.kind == "engine_object" and self.raw_wxf_base64 is None:
            raise ValueError("engine_object requires raw WXF")
        return self


class ExecutionOutcome(ClosedModel):
    schema_version: Literal["minerva.outcome/1"]
    request_id: str
    attempt_id: str | None
    manifest_hash: Digest | None
    phase: Literal["preparation", "execution"]
    execution_status: Literal[
        "succeeded", "precondition_blocked", "validation_failed", "timed_out",
        "resource_exceeded", "engine_failed", "cancelled", "not_executed",
    ]
    solver_outcome: Literal[
        "computed", "empty_solution_set", "no_symbolic_solution_found", "unevaluated",
    ] | None
    error: ErrorInfo | None
    outputs: dict[str, OutputRecord]
    checks: list[CheckRecord]
    support: EvidenceSummary | None
    environment: EngineEnvironment | None
    effective_numeric_config: dict[str, JsonValue]
    timings_ms: dict[str, float | None]

    @model_validator(mode="after")
    def preparation_has_no_execution_identity(self) -> "ExecutionOutcome":
        if self.phase == "preparation" and (
            self.attempt_id is not None or self.manifest_hash is not None or self.environment is not None
        ):
            raise ValueError("preparation outcome cannot carry an attempt, manifest, or engine environment")
        return self


class PreparationResult(ClosedModel):
    schema_version: Literal["minerva.preparation/1"]
    status: Literal["ready", "precondition_blocked", "rejected"]
    manifest: ExecutionManifest | None = None
    outcome: ExecutionOutcome | None = None
    error: ErrorInfo | None = None

    @model_validator(mode="after")
    def one_arm(self) -> "PreparationResult":
        present = (self.manifest is not None, self.outcome is not None, self.error is not None)
        expected = {
            "ready": (True, False, False),
            "precondition_blocked": (False, True, False),
            "rejected": (False, False, True),
        }
        if present != expected[self.status]:
            raise ValueError("status requires exactly its matching result arm")
        return self


class ComputeResponse(ClosedModel):
    schema_version: Literal["minerva.compute-response/1"]
    request_id: str = Field(min_length=1)
    manifest: ExecutionManifest | None
    outcome: ExecutionOutcome | None
    error: ErrorInfo | None

    @model_validator(mode="after")
    def has_result(self) -> "ComputeResponse":
        if self.outcome is None and self.error is None:
            raise ValueError("response requires outcome or error")
        return self
