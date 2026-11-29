# session-harness Spec Delta

## MODIFIED Requirements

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

## ADDED Requirements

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
