# computation-api Spec Delta

## Purpose

Defines the synchronous, database-independent mathematical computation HTTP boundary, including self-contained inputs, complete execution results and replay materials, structured service failures, and cancellation without granting arbitrary Wolfram execution access.

## ADDED Requirements

### Requirement: Versioned synchronous computation endpoint
The service SHALL expose `POST /api/v1/compute` for one self-contained operator request and return its complete preparation and execution result synchronously. The API major version MUST be independent of project milestones and replay format versions. The endpoint MUST NOT require a Session or database, maintain cross-request idempotency, or expose raw WXF execution.

#### Scenario: Computing without a database
- **WHEN** the service receives a valid request containing symbols, assumptions, one registered operator, typed arguments, published ports and all required input definitions while no database is running
- **THEN** it executes the computation and returns full mathematical payloads, conditions, checks, content identities and a saveable Manifest, without claiming a persistent commit

#### Scenario: No legacy or raw execution endpoint
- **WHEN** a caller requests the old `/api/compute` or private `/eval` route, or supplies source code or an executable Manifest to the public compute route
- **THEN** obsolete routes are absent and executable input is rejected; no compatibility alias or arbitrary program evaluation is provided

#### Scenario: Repeated independent requests
- **WHEN** a caller submits the same valid independent mathematical request twice
- **THEN** both are independent calls; the service does not promise persistent deduplication or result retrieval after disconnection

### Requirement: Bounded self-contained mathematical input
The public boundary SHALL validate a bounded 1 MiB JSON request, reject duplicate keys and unknown fields, and require every referenced mathematical definition to be supplied in the request. It MUST assign input-definition provenance itself and MUST NOT trust caller-asserted acceptance, verification, or session ownership. Unsupported explicit execution settings MUST be rejected before acquiring a kernel.

#### Scenario: Missing definition or forged verification
- **WHEN** a request references a missing input or reconstruction dependency, or claims that a supplied definition is an accepted verified session record
- **THEN** the request receives a structured 422 error without kernel execution or database lookup

#### Scenario: Malformed and oversized input
- **WHEN** JSON is malformed, has duplicate keys, or exceeds the request byte limit while streaming
- **THEN** the service returns a bounded 400 or 413 error respectively before full unbounded allocation or kernel acquisition

#### Scenario: Unsupported numeric or memory setting
- **WHEN** a request explicitly supplies a non-null unsupported working precision, tolerance or seed, or contains `memory_mb`
- **THEN** it receives 422 with `unsupported_configuration` and the offending field, rather than silently ignoring the setting

### Requirement: Explicit reconstruction binding
Each referenced reconstruction definition SHALL explicitly bind one declared `sym_` symbol via `defines_symbol`; a closure MUST reject missing, duplicate or inconsistent bindings and cycles. Top-level input definitions SHALL NOT define a symbol. A definition's local key is its identity, not an implicit symbol binding, and the mathematical payload remains free of binding metadata.

#### Scenario: Reconstruction binding is explicit
- **WHEN** a referenced definition omits `defines_symbol`, names an undeclared symbol, or two definitions in one closure claim the same symbol
- **THEN** preparation returns a structured 422 validation failure before compilation or kernel acquisition

### Requirement: Mathematical outcomes are distinct from HTTP failures
The service SHALL return HTTP 200 for completed mathematical outcomes, including precondition blocking, no symbolic solution, empty solutions, failed verification and insufficient evidence. It MUST return candidate payloads and evidence when available, avoid fabricated acceptance for absent outputs, and never treat HTTP success as proof or persistent commit.

#### Scenario: Failed verification with a candidate
- **WHEN** an operator returns a candidate whose fixed verification fails
- **THEN** the HTTP response is 200 and includes the candidate, failed check and rejected assessment, without reporting the mathematics as verified

#### Scenario: Preparation blocks before evaluation
- **WHEN** deterministic host-side checks establish inconsistent assumptions or an unmet input obligation before compilation
- **THEN** the service returns 200 with a preparation-phase `precondition_blocked` outcome, no kernel acquisition and a null executable Manifest

### Requirement: Structured service failure mapping
The service SHALL map stable error codes to HTTP status without exception-message matching: queue full, queue timeout and confirmed pool unavailability to 503; execution deadline exhaustion to 504; kernel crash and internal protocol or implementation failure to 500. Invalid requests MUST receive 4xx. Resource failures MUST return bounded errors and no partial mathematical outputs.

#### Scenario: Distinguishing three availability failures
- **WHEN** a request encounters a full waiting queue, expires while waiting, or finds every slot permanently unavailable with no recovery pending
- **THEN** it receives 503 with `queue_full`, `queue_timeout`, or `pool_unavailable` respectively

#### Scenario: Distinguishing timeout from engine failure
- **WHEN** an execution exhausts its deadline or its kernel crashes before a complete result is acquired
- **THEN** the response is respectively 504 with `execution_timeout` or 500 with `kernel_failed`, preserving the failing stage and no partial outputs

#### Scenario: Oversized result
- **WHEN** serialized WXF, mathematical payloads, or the bounded complete response exceed their applicable limits
- **THEN** the service returns 500 with `output_limit_exceeded` and no truncated successful mathematical result

#### Scenario: Result survives subsequent cleanup failure
- **WHEN** a complete result has been acquired and validated but subsequent task-symbol cleanup fails
- **THEN** the service returns its normal mathematical outcome without a cleanup warning, while internal logs and health record retirement and replacement of the kernel

### Requirement: Request cancellation follows execution state
The service SHALL propagate disconnection or cancellation into the shared runtime. A queued cancellation MUST remove the request. Cancellation during evaluation MUST terminate and retire the leased kernel. If a complete result was acquired first, bounded cleanup MUST finish and a clean kernel can be reused. The service MUST NOT retain disconnected jobs for later retrieval.

#### Scenario: Queued client disconnects
- **WHEN** a client disconnects before its request is leased a kernel
- **THEN** the queue slot is released and that request never evaluates later

#### Scenario: Completion wins a cancellation race
- **WHEN** complete result acquisition wins the state transition before cancellation arrives
- **THEN** cleanup proceeds within its own deadline and successful cleanup allows reuse, without restarting solely because the client disconnected

#### Scenario: Cancellation wins a completion race
- **WHEN** cancellation wins while the kernel is still evaluating
- **THEN** the evaluation is stopped, the kernel is not returned to the ready pool, and no automatic replay or duplicate replacement occurs
