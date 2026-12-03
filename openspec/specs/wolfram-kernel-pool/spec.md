# wolfram-kernel-pool Specification

## Purpose

Defines the isolated, pre-warmed Wolfram Engine kernel pool runtime that provides stateless per-task exclusive kernel leases, immediate post-task destruction and asynchronous replenishment, zero cross-task symbol leakage, and automatic recovery from kernel failures.

## Requirements

### Requirement: Configurable pre-warmed kernel pool
The runtime SHALL maintain a configured pool of kernel slots, defaulting to 2 and fully supporting 1. Capacity MUST bound live kernel processes and reserved starts, including processes whose exit is unconfirmed. HTTP startup MUST precede asynchronous kernel warm-up. At least one healthy slot permits service, and changing configured capacity MUST NOT require mathematical or session code changes.

#### Scenario: Pool initializes to configured capacity
- **WHEN** the service starts with valid capacity N
- **THEN** HTTP and health respond while up to N slots warm asynchronously, computation can use the first healthy slot, and further starts do not exceed N

#### Scenario: Pool capacity changes via configuration
- **WHEN** the runtime starts with another valid capacity, including 1
- **THEN** it manages that capacity without changing worker or session logic, and condition checks, computation and verification can all complete on one kernel

#### Scenario: Exit confirmation is required before replacement
- **WHEN** a failed kernel has not been confirmed exited
- **THEN** it still occupies capacity and no replacement is started for its slot, even when N is 1

### Requirement: Single-task exclusive lease and verified reuse
Each request SHALL exclusively lease one healthy kernel. Normal completion MUST reuse that kernel after task-symbol cleanup is confirmed. Runtime failure or unconfirmed cleanup MUST retire it; replacement MUST wait for confirmed exit. Isolation applies to trusted controlled programs, not arbitrary Wolfram code. Mathematical blocking or verification failure alone MUST NOT force replacement.

#### Scenario: Zero symbol leakage between consecutive tasks
- **WHEN** a controlled task creates task-owned symbols and completes, then another task uses the same kernel with different assumptions and inputs
- **THEN** the earlier task symbols and definitions are absent, assumptions do not leak, and results agree with fresh-kernel controls without requiring a fresh process for each task

#### Scenario: Concurrent requests lease independent kernels
- **WHEN** two requests execute while two healthy kernels are available
- **THEN** their evaluations overlap on distinct exclusively leased processes without sharing mutable task state

#### Scenario: Mathematical verification failure does not destroy a healthy kernel
- **WHEN** a task produces a rejected or needs_review candidate but runtime delivery and cleanup succeed
- **THEN** the kernel returns to the ready pool and the mathematical outcome remains the worker's responsibility

### Requirement: Stateless controlled local evaluation boundary
The runtime SHALL accept trusted in-process WXF bytes, scope metadata, millisecond limits and cancellation, without an internal HTTP endpoint. It MUST preserve held deserialization and single-layer held serialization of the actual result, enforce bounded input/output, and return actual engine environment or structured errors without display formatting. It MUST NOT accept raw source, arbitrary cleanup code or operator/session schemas.

#### Scenario: Evaluation returns structured result within limits
- **WHEN** a trusted worker submits an uncompressed `8:` program with valid scope and budgets that evaluates a temporary result variable to 2
- **THEN** the runtime returns actual environment and uncompressed WXF containing single-argument System HoldComplete around 2, not the variable name, without internal Base64 HTTP transport or a display field

#### Scenario: Enforcing wall-clock and output-size cutoffs
- **WHEN** execution exceeds its own deadline across decode, evaluation and serialization, or its WXF output exceeds the limit
- **THEN** the runtime retires the instance, returns a structured execution or output-limit error without partial results, and only replenishes after exit confirmation; cleanup uses its separate deadline

#### Scenario: Rejecting malformed, compressed, or raw-string evaluation requests
- **WHEN** a caller submits raw source, arbitrary cleanup text, compressed `8C:` WXF, oversized bytes, malformed WXF or an invalid task scope
- **THEN** the runtime rejects the request without evaluating it or corrupting pool state

### Requirement: Isolated runtime execution boundary
The mathematical worker and the sole shared pool SHALL run in one compute service process and non-root container, with kernels as child processes and explicit shared CPU, memory and process limits. Code MUST be baked into the image; runtime mounts MUST be limited to the external license directory, excluding host source and database directories. The service MUST prevent uncoordinated duplicate pool owners.

#### Scenario: Runtime operates without host workspace mounts
- **WHEN** the standard compute container starts
- **THEN** it contains its worker/runtime code and dependencies, runs non-root with configured shared limits, mounts only the license directory, and needs no database or host workspace mount

#### Scenario: Multiple web processes would multiply kernel capacity
- **WHEN** deployment configuration would create separate uncoordinated pool owners in multiple web processes or replicas
- **THEN** startup or deployment validation rejects that configuration rather than silently multiplying N

### Requirement: Automatic self-healing after kernel crash
The runtime SHALL report a structured failure for a crashed or unresponsive evaluation and replenish the failed slot only after confirmed process exit. Each start MUST have a deadline and each recovery cycle MUST have a finite attempt limit. Exhaustion MUST leave the slot unavailable with a diagnostic, without an endless retry loop or automatic task replay; explicit service restart is the initial recovery mechanism.

#### Scenario: Pool recovers after forced kernel failure
- **WHEN** Task 1's kernel exits abnormally and replacement succeeds within the recovery policy
- **THEN** Task 1 receives kernel_failed, the old process is confirmed gone before replacement, and a subsequent Task 2 succeeds without replaying Task 1

#### Scenario: Recovery attempts are exhausted
- **WHEN** a slot fails every permitted start attempt
- **THEN** it remains unavailable with the failure reason; other healthy slots continue serving, or the service reports pool_unavailable if no usable or recoverable slots remain

### Requirement: Bounded FIFO waiting with independent wait deadlines
The runtime SHALL maintain a FIFO waiting queue defaulting to 2*N pending requests and a configurable 30-second wait deadline per request. Waiting MUST NOT consume the execution budget. Full queues and expired waits MUST produce distinct errors. Requests MUST be removable on cancellation and MUST NOT execute after cancellation or expiry.

#### Scenario: Queue full and wait timeout remain distinct
- **WHEN** all kernels are busy and 2*N requests already wait, or an admitted waiter reaches its deadline
- **THEN** the next request receives queue_full immediately, while the expired waiter receives queue_timeout and cannot subsequently acquire a kernel

#### Scenario: Temporary lack of ready kernels permits waiting
- **WHEN** no kernel is ready because of startup, active work, cleanup or bounded replacement, and queue capacity remains
- **THEN** the request can wait rather than immediately receiving pool_unavailable, and receives its full execution budget if leased before expiry

#### Scenario: FIFO with a cancelled waiter
- **WHEN** several requests wait and a middle waiter cancels
- **THEN** that request is removed and remaining live waiters retain admission order

### Requirement: Bounded execution cleanup and termination decisions
The runtime SHALL independently bound execution, cleanup and exit confirmation using monotonic deadlines, with default cleanup and exit-confirmation budgets of 5 seconds each. Execution MUST cover decode, computation, checks and serialization after lease acquisition. A bounded failure response MUST NOT wait for replacement warm-up. Unconfirmed exit MUST quarantine the slot and retain its capacity charge.

#### Scenario: Cleanup times out after result acquisition
- **WHEN** a complete valid result was acquired but cleanup exceeds its budget
- **THEN** the normal result remains deliverable, the kernel is retired, and internal diagnostics record cleanup_timeout

#### Scenario: Exit confirmation times out
- **WHEN** process termination cannot be confirmed within its budget
- **THEN** the slot is quarantined, no replacement is launched while the process remains unconfirmed, other slots continue serving, and the original error is not hidden by indefinite teardown

### Requirement: Task-owned symbol reclamation after result capture
The runtime SHALL construct fixed cleanup from validated task-scope metadata, capture complete result bytes before removing task symbols, and confirm reclamation before reuse. Cleanup MUST target only surviving task-owned symbols and definitions, without resetting all kernel state or redoing assumption restoration already guaranteed by language scoping. Cleanup failure MUST retire the instance.

#### Scenario: Cleanup cannot corrupt a saved symbolic result
- **WHEN** a result contains task symbols or an unmapped engine object
- **THEN** its WXF bytes and interpretation material are secured before symbols are removed, so caller-side reading remains valid after reclamation

#### Scenario: Unsafe or unconfirmed cleanup
- **WHEN** cleanup attempts cannot confirm removal of symbols in the validated task scope
- **THEN** the instance is never returned to ready; any previously acquired complete trustworthy result is retained and the cleanup fault is logged internally

### Requirement: Cancellation and completion have a single terminal decision
The runtime SHALL resolve cancellation against complete-result acquisition atomically. Cancellation before acquisition MUST stop and retire an active kernel; acquisition first MUST permit bounded cleanup and reuse. Lease return, retirement and replenishment MUST each occur at most once for an evaluation.

#### Scenario: Late cancellation preserves reusable capacity
- **WHEN** cancellation arrives after complete-result acquisition and cleanup succeeds
- **THEN** the kernel can be reused without a replacement caused solely by the late cancellation

#### Scenario: Concurrent failure notifications do not double-replace
- **WHEN** disconnect, execution timeout and kernel exit are observed concurrently
- **THEN** the evaluation has one terminal decision and its slot has at most one replacement cycle, respecting N

### Requirement: Capacity health and stage observability
The service SHALL expose startup, available, degraded and unavailable health with ready, busy, cleanup, recovery, quarantine, failed-slot and queue counts. Zero ready MUST NOT alone mean unavailable. Internal metrics MUST distinguish queue, evaluation, serialization, cleanup, termination and cold-start costs, record process reuse and bounded failure reasons, and exclude mathematical payloads and license secrets.

#### Scenario: Busy versus unavailable
- **WHEN** all healthy slots are leased, or all slots have exhausted recovery with no work or recovery able to restore capacity
- **THEN** health distinguishes busy service from confirmed unavailability, including pending requests and the relevant slot reasons

### Requirement: Sustained reuse and reproducible performance evidence
Healthy kernels SHALL remain reusable without default task-count or elapsed-time retirement. Acceptance MUST include sustained execution and fixed baseline comparisons of destroy-after-task versus reuse at N=1 and N=2, recording environment, inputs, repetitions, stage times and process identities. Numerical performance thresholds MUST be set from baseline measurements before final acceptance, not asserted without data.

#### Scenario: Warm sequential requests reuse the same process
- **WHEN** repeated controlled small tasks complete normally on a capacity-one service
- **THEN** process identity proves reuse and each task does not incur a replacement cold start

#### Scenario: Sustained execution reveals resource accumulation
- **WHEN** a fixed long sequence is run with symbol-count, memory and latency observations
- **THEN** the acceptance report records trends and any accumulation is investigated before declaring reuse acceptable, without hiding it behind an arbitrary periodic restart
