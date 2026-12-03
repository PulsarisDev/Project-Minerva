# session-harness Specification

## Purpose

Defines the deterministic, LLM-free computational context manager that owns logical sessions, immutable versioned computation records, shared physical assumptions, whitelisted function definitions, provenance tracking, and cross-session isolation independently of Wolfram kernel lifecycles.

## Requirements

### Requirement: Logical session lifecycle independent of kernels
The system SHALL allow creating, inspecting, and closing logical sessions as persistent computation scopes completely decoupled from Wolfram kernel process lifecycles. Committed records within a session MUST remain readable after any kernel terminates or restarts.

#### Scenario: Committed records survive kernel termination
- **WHEN** a task commits a verified record into a session and the Wolfram kernel executing that task is destroyed
- **THEN** a subsequent read or task in the same session still resolves that committed record intact

### Requirement: Immutable versioned records with provenance
The system SHALL store each committed mathematical object as an immutable record identified by `record_id` within its session, recording `kind`, `type`, `payload` (with raw WXF in binary `BYTEA` required for `engine_object` and optional otherwise), `payload_hash`, `record_hash`, `validity`, `relation`, `manifest_id`, and separate `reconstruction` and `provenance` dependency edges. Multi-subject `verification_checks` and `record_acceptance_events` MUST be append-only, updating each record's acceptance projection atomically.

#### Scenario: Updating context preserves earlier references
- **WHEN** a session updates an alias `H` in a new `context_revision` or advances assumptions
- **THEN** the earlier `record_id` continues to resolve to its original immutable payload, `record_hash`, and validity conditions

#### Scenario: Downstream task reads result and validity conditions
- **WHEN** a subsequent task in the same session references an earlier accepted record as a premise
- **THEN** the harness supplies the stored mathematical object, its validity conditions, and its `reconstruction` dependencies, recording the upstream reference as a `provenance` dependency without unnecessarily loading non-reconstruction ancestors

#### Scenario: Separating reconstruction dependencies from provenance dependencies
- **WHEN** Record `C` stores a self-contained matrix computed from Records `A` and `B`
- **THEN** `A` and `B` are recorded as `provenance` dependencies without forcing `A` and `B` to be loaded as `reconstruction` dependencies when a later task consumes `C`

#### Scenario: Appending verification checks and acceptance events without mutating records
- **WHEN** a multi-subject verification check and acceptance decision event are appended for a committed record
- **THEN** the check binds all compared `(record_id, record_hash, role)` subjects, the acceptance event records `policy_version` and `check_ids`, and the record's projected `acceptance_status` updates without mutating its payload or `record_hash`

### Requirement: Session-level shared physical assumptions
A session SHALL maintain immutable `context_revisions` that freeze declared `symbols` (`symbol_id` metadata), `shared_assumptions`, and optional `aliases`, advancing monotonically via compare-and-swap on `expected_revision`. Each task MUST bind to an explicit `context.revision` (or lock the latest revision at first admission into its `ExecutionManifest`) and combine it with task-only `local_assumptions` that MUST NOT mutate shared context.

#### Scenario: Automatic assumption injection and provenance capture
- **WHEN** a session has active shared assumptions in its locked `context_revision` (for example `m > 0` and `hbar > 0`) and a task executes against that revision without re-listing them
- **THEN** those shared assumptions are combined with `local_assumptions` into `ExecutionManifest`, applied during evaluation, and attached to the committed record's validity conditions

#### Scenario: Retrying or re-evaluating a task after context revision update
- **WHEN** a session advances from `context_revision` 4 to 5 with modified shared assumptions while an earlier task bound to revision 4 is re-submitted or explicitly retried
- **THEN** the task continues to reference the frozen `symbols` and `shared_assumptions` of revision 4 stored in its `ExecutionManifest`

#### Scenario: Optimistic concurrency control on context updates
- **WHEN** two callers attempt to advance `context_revision` with the same `expected_revision`
- **THEN** one update commits the next revision and the stale update fails with a revision conflict error

#### Scenario: Local assumptions remain scoped to a single task
- **WHEN** a task runs with `local_assumptions` under `context_revision` 1
- **THEN** those local assumptions apply only to that task's effective assumptions and output validity, and subsequent tasks under revision 1 do not inherit them

### Requirement: Whitelisted worker-constructed function records
The system SHALL register initial mathematical objects (`expression`, `vector`, `row_vector`, `matrix`) and pure mathematical functions (`kind: "function"` with typed `parameters`, whitelisted AST `body`, server-extracted `free_symbols`, and accepted `reconstruction` dependencies) through deterministic `register_record` APIs without an `alias` parameter (alias updates use `create_context_revision`) and without `Task.define_function`. The server MUST assign `acceptance_basis` (`input_definition`, `declared_assumption`, `verification_passed`) and forbid callers from self-asserting verification or analyticity tags.

#### Scenario: Defining and referencing a whitelisted function
- **WHEN** a pure function `f(u) = u^2 + Delta` is registered via `register_record` with server-assigned `acceptance_basis: "input_definition"`, no kernel persists, and a later task invokes `f` via `apply` on a fresh kernel
- **THEN** the harness supplies the function's explicit definition and reconstruction dependencies so the fresh kernel reconstructs and evaluates `f` accurately

#### Scenario: Rejecting arbitrary Wolfram code in function definition
- **WHEN** a caller attempts to register a function or initial object containing non-whitelisted constructs, undeclared `symbol_id`s, unaccepted dependencies, or raw Wolfram code
- **THEN** the harness rejects the registration before any kernel evaluation and commits no record

#### Scenario: Preventing caller-forged verification status or assumption promotion on registration
- **WHEN** a caller registers an equality expression `eq(x, 0)` or attempts to supply `verification_passed` or `analytic_taylor` on `register_record`
- **THEN** the harness rejects forged verification/analyticity fields, assigns `acceptance_basis: "input_definition"`, and does not automatically promote the expression into shared assumptions

### Requirement: Gating unverified and failed records from verified reuse
The system SHALL retain `rejected` and `needs_review` records as immutable diagnostic evidence, enforce four-part admission (`committed ∧ accepted ∧ input_conditions_satisfied ∧ operator_adapter_compatible`) for premise consumption, and distinguish Harness read roles `premise` (strictly requiring `accepted`) from `verification_subject` (permitting reads of unaccepted candidates for future verification without treating them as established premises).

#### Scenario: Blocking downstream reference to a failed record
- **WHEN** a computation task references a session record whose `acceptance_status` is `rejected` or `needs_review` under read role `premise`
- **THEN** the harness rejects the task before kernel evaluation and reports that the referenced record is not accepted

#### Scenario: Reading an unaccepted candidate as verification_subject without premise promotion
- **WHEN** a caller queries a committed `needs_review` record using read role `verification_subject`
- **THEN** the harness returns the record for inspection or verification without allowing it to be used as a mathematical premise

### Requirement: Strict cross-session isolation
The system SHALL enforce strict isolation between distinct sessions. A task executing in one session MUST NOT read, reference, or merge records, assumptions, or functions belonging to any other session.

#### Scenario: Cross-session reference is rejected
- **WHEN** a task submitted to Session B includes a record reference belonging to Session A
- **THEN** the harness rejects the reference with an isolation error and does not expose Session A's content

### Requirement: Task idempotency, retry separation, and single-commit persistence
After bounded JSON parsing and session checks, the harness SHALL enforce `(session_id, task_id)` idempotency by comparing `request_hash` under the task's fixed versions, resolve a consistent self-contained input snapshot, call persistence-free preparation, persist the returned immutable `ExecutionManifest` and a Harness-owned `Attempt` under `REPEATABLE READ`, and release transactions before execution, return existing states on duplicate submission without new attempts, allow explicit transient-failure retry reusing the manifest, and ensure at most one output commit per task.

#### Scenario: Re-submitting an identical task returns the existing result without new attempts
- **WHEN** a caller re-submits an existing `(session_id, task_id)` with an identical canonical `TaskRequest` (whether previously committed or failed, and even after `context_revision` advances)
- **THEN** the harness returns the existing task status/result pinned to its original `ExecutionManifest` without running a kernel or creating a new `Attempt`

#### Scenario: Re-using a task_id with different request payload raises conflict
- **WHEN** a caller submits an existing `(session_id, task_id)` with a different canonical request payload
- **THEN** the harness rejects the request with `IDEMPOTENCY_CONFLICT`

#### Scenario: Explicit retry of a transient failure reuses the fixed ExecutionManifest
- **WHEN** a caller explicitly retries a task that failed due to a transient error (such as timeout or kernel crash) rather than deterministic precondition conflict
- **THEN** the Harness creates a new `Attempt` bound to the original immutable `ExecutionManifest`, confirms the prior execution has ended, and invokes the worker on a healthy compatible kernel without requiring a newly started process

#### Scenario: Concurrent attempts racing on the same task produce at most one commit
- **WHEN** two execution attempts race to commit outputs for the same `(session_id, task_id)`
- **THEN** PostgreSQL uniqueness constraints allow at most one valid output commit and prevent duplicate output records

### Requirement: Caller-owned atomic persistence around independent execution
The Harness SHALL own consistent context and input resolution, execution registration and atomic persistence around the independent worker. It MUST save executable replay material before evaluation, hold no database transaction during computation, and atomically commit outputs, dependencies, scoped checks, acceptance events and task results. The worker MUST NOT perform these database operations or claim their success.

#### Scenario: Failed or crashed task leaves prior session state intact
- **WHEN** Task 1 commits an accepted record and Task 2 subsequently fails because of a budget limit, precondition block or kernel crash
- **THEN** Harness coordination preserves Task 1's records, records Task 2's appropriate non-commit outcome, and permits later eligible use of the earlier records

#### Scenario: Prepare and execute do not require persistence
- **WHEN** the Harness calls preparation and then execution with already-resolved inputs
- **THEN** neither worker phase reads or writes the database, and only the Harness's successful final transaction can declare output_commit_status committed

#### Scenario: Returned evidence is persisted without reclassification
- **WHEN** the worker returns complete payloads, scoped checks and a versioned acceptance assessment
- **THEN** the Harness binds local output and subject identities to persistent identities atomically, preserves actual evidence kinds and inherited limitations, and does not substitute a separate mathematical policy

#### Scenario: Independent service does not imply a complete session API
- **WHEN** v2.1 is deployed without a database
- **THEN** independent computation remains available without implementing Session HTTP operations, recovery jobs or persistent result retrieval
