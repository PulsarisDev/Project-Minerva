# wolfram-kernel-pool Specification

## Purpose

Defines the isolated, pre-warmed Wolfram Engine kernel pool runtime that provides stateless per-task exclusive kernel leases, immediate post-task destruction and asynchronous replenishment, zero cross-task symbol leakage, and automatic recovery from kernel failures.

## Requirements

### Requirement: Configurable pre-warmed kernel pool
The runtime SHALL maintain a pool of pre-warmed, clean Wolfram Engine kernel processes whose capacity is controlled by configuration (defaulting to 2 to match the developer license limit) so capacity can be scaled through configuration without changing worker or session logic.

#### Scenario: Pool initializes to configured capacity
- **WHEN** the runtime starts with pool size configured to `N` (default `2`)
- **THEN** the runtime pre-warms `N` independent clean Wolfram kernel processes and reports healthy readiness once at least one clean kernel is available (and replenishes to `N`)

#### Scenario: Pool capacity changes via configuration
- **WHEN** the runtime is started with a different valid pool size configuration
- **THEN** the pool manages that configured number of kernel slots without modifying worker or session code

### Requirement: Single-task exclusive lease and destroy-on-release
Each evaluation request SHALL acquire exclusive ownership of one clean kernel from the pool. Upon completion (success, error, or timeout), the runtime MUST immediately terminate and discard that kernel and asynchronously start a fresh clean kernel to replenish the slot, guaranteeing zero symbol leakage between tasks.

#### Scenario: Zero symbol leakage between consecutive tasks
- **WHEN** Task 1 defines or assigns symbols during its evaluation and completes, and Task 2 subsequently checks for those symbols without re-injecting them
- **THEN** Task 2 executes on a fresh kernel where none of Task 1's symbols or temporary definitions exist

#### Scenario: Concurrent requests lease independent kernels
- **WHEN** two evaluation requests arrive while two pre-warmed kernels are available
- **THEN** each request executes on its own exclusive kernel without sharing mutable kernel state

### Requirement: Stateless controlled local evaluation boundary
The runtime SHALL expose only a local evaluation interface (`minerva.runtime/2`) accepting uncompressed Base64 WXF (`8:`) with explicit wall-clock and output-size limits, enforcing pre-decode size limits, deserializing via `BinaryDeserialize[..., HoldComplete]`, evaluating once, and lexically substituting the evaluated result envelope into `HoldComplete` via `With` before returning uncompressed WXF (`8:`), engine version, and bounded error info (without display formatting). It MUST NOT know operator/session schemas or accept raw source strings.

#### Scenario: Evaluation returns structured result within limits
- **WHEN** the worker submits an uncompressed Base64 WXF (`8:`) program payload with a wall-clock limit and output-size limit (for example evaluating `res = 2`)
- **THEN** the runtime evaluates it on a leased clean kernel and returns `status: "ok"`, `engine_version`, and an uncompressed `8:` Base64 WXF containing single-layer single-argument `HoldComplete` around the actual evaluated value (`2`, not symbol `res`) without any `display` field

#### Scenario: Enforcing wall-clock and output-size cutoffs
- **WHEN** an evaluation exceeds its wall-clock timeout (across decode, evaluation, serialization, and cleanup) or serialized WXF output size limit
- **THEN** the runtime aborts the evaluation, terminates and kills the leased kernel across all failure/disconnect paths, returns a structured budget-exceeded runtime error, and replenishes a clean kernel

#### Scenario: Rejecting malformed, compressed, or raw-string evaluation requests
- **WHEN** a caller submits raw Wolfram source code, compressed `8C:` WXF, oversized HTTP payloads before Base64 decode, or malformed WXF bytes
- **THEN** the runtime rejects the request cleanly with a structured protocol error without corrupting the kernel pool

### Requirement: Isolated runtime execution boundary
The runtime SHALL execute inside a persistent container running as a non-root user with explicit CPU, memory, and process-count limits. The container MUST mount only the external Wolfram license directory required for activation and MUST NOT mount host project source code or database data directories.

#### Scenario: Runtime operates without host workspace mounts
- **WHEN** the runtime container starts in the standard deployment configuration
- **THEN** it runs as a non-root user within configured resource limits and has no access to host workspace source files or persistent session storage

### Requirement: Automatic self-healing after kernel crash
If a leased kernel crashes, exits unexpectedly, or becomes unresponsive during an evaluation, the runtime SHALL return a structured kernel-failure error for that evaluation and automatically replace the failed slot with a newly initialized clean kernel.

#### Scenario: Pool recovers after forced kernel failure
- **WHEN** a kernel terminates abnormally during Task 1
- **THEN** Task 1 receives a structured kernel failure error, the pool spawns a replacement clean kernel, and a subsequent Task 2 succeeds normally
