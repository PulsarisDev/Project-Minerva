# computation-worker Specification

## Purpose

Defines the deterministic, LLM-free computation worker that validates parameterized JSON IR tasks against operator contracts and resource budgets, resolves session context, executes controlled Wolfram evaluations and operator-owned verification, and commits structured conclusions back to the session harness.

## Requirements

### Requirement: Deterministic JSON IR validation and execution without LLM
The worker SHALL execute parameterized JSON IR tasks deterministically using rule-based code without invoking any LLM. Each task MUST specify a registered operator name and parameters conforming to that operator's registry specification; unknown operators or schema-invalid inputs MUST be rejected before kernel execution.

#### Scenario: Executing a valid single-task computation
- **WHEN** a caller submits a valid JSON IR task for one of the 13 registered operators
- **THEN** the worker resolves the operator definition from the registry, evaluates it on a leased clean kernel, runs the operator's verification procedure, and returns a structured task result

#### Scenario: Rejecting an unregistered operator or invalid parameters
- **WHEN** a task specifies an unregistered operator name or omits required operator parameters
- **THEN** the worker rejects the task without acquiring a kernel and returns a structured validation error or `insufficient_parameters` status

### Requirement: Controlled expression whitelist without arbitrary code execution
The worker SHALL construct all Wolfram expressions strictly from validated structured inputs, whitelisted mathematical symbols/functions, and resolved session records. Tasks MUST NOT submit arbitrary Wolfram source code, unrestricted function names, arbitrary options, callbacks, or package paths, and raw text MUST NOT be evaluated via unguarded string evaluation.

#### Scenario: Blocking raw Wolfram code injection
- **WHEN** a task parameter attempts to inject arbitrary Wolfram commands, system calls, or non-whitelisted symbols (such as file I/O or shell execution)
- **THEN** the worker rejects the task during input validation before contacting the kernel pool

### Requirement: Five-dimension per-task resource budget enforcement
The worker SHALL enforce five resource upper bounds on every task: wall-clock time ≤ 120 seconds, working precision ≤ 64, matrix order ≤ 64, expression depth ≤ 32, and serialized output size ≤ 1 MiB. Exceeding any bound MUST fail the task immediately without committing partial environment changes.

#### Scenario: Static pre-execution budget violation
- **WHEN** a task requests working precision > 64, a matrix with dimension > 64, or an expression with AST depth > 32
- **THEN** the worker fails the task before kernel execution and commits no partial session modifications

#### Scenario: Runtime wall-clock or output-size budget violation
- **WHEN** a task exceeds the 120-second wall-clock limit or produces output larger than 1 MiB during execution
- **THEN** the worker fails the task, discards any uncommitted state changes, and leaves all previously committed session records intact

### Requirement: Operator-owned verification and canonical conclusions
The worker SHALL execute both computation and verification within the task's local leased kernel state according to the operator's built-in verification configuration, without acquiring a second kernel for cross-checking. Every completed task MUST report one of five canonical statuses: `verified`, `failed`, `unverified`, `no_closed_form`, or `insufficient_parameters`.

#### Scenario: Symbolic identity verification succeeds
- **WHEN** an operator configured for symbolic identity verification computes a result whose canonical difference from the verification check simplifies to zero
- **THEN** the worker returns status `verified`

#### Scenario: Residual verification threshold enforcement
- **WHEN** an operator configured for residual back-substitution evaluates a candidate solution
- **THEN** the worker returns status `verified` if and only if the maximum absolute residual is `<= 1e-6`, and returns `failed` otherwise

#### Scenario: Operator configured without verification
- **WHEN** an operator entry is configured as non-verifying
- **THEN** the worker returns the computed output with status `unverified` rather than `verified`

### Requirement: Symbolic PDE operator semantics
For the `pde` operator, the worker SHALL accept a single partial differential equation with its unknown function, independent variables, equation body, and initial or boundary conditions (from task inputs or session assumptions), solving symbolically only.

#### Scenario: Closed-form PDE solution passes back-substitution
- **WHEN** a `pde` task yields a closed-form symbolic solution whose back-substitution into the PDE and conditions satisfies the verification criterion
- **THEN** the worker returns status `verified` along with the closed-form solution

#### Scenario: PDE without closed-form symbolic solution
- **WHEN** Wolfram cannot produce a closed-form symbolic solution for a well-formed `pde` task
- **THEN** the worker returns status `no_closed_form` without falling back to numerical PDE approximation

#### Scenario: PDE missing required conditions or inputs
- **WHEN** a `pde` task lacks required initial/boundary conditions or mandatory parameters
- **THEN** the worker returns status `insufficient_parameters`

### Requirement: Atomic session commit and failure safety
When a task runs inside a session, the worker SHALL resolve referenced records and active session assumptions before execution, and commit the resulting record (value, status, validity conditions, provenance) atomically only after evaluation and verification finish. If a task fails due to validation, budget overflow, or kernel crash, no partial environment modifications SHALL be committed and previously committed records MUST remain untouched.

#### Scenario: Failed or crashed task leaves prior session state intact
- **WHEN** Task 1 commits a verified record in a session and Task 2 subsequently fails due to a budget limit or kernel crash
- **THEN** Task 2 commits no partial environment changes, and Task 1's committed record remains intact and usable by Task 3
