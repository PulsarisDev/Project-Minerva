# computation-worker Specification

## Purpose

Defines the deterministic, LLM-free computation worker that validates parameterized JSON IR tasks against operator contracts and resource budgets, resolves session context, executes controlled Wolfram evaluations and operator-owned verification, and commits structured conclusions back to the session harness.

## Requirements

### Requirement: Deterministic JSON IR validation and execution without LLM
The worker SHALL execute parameterized `TaskRequest` payloads deterministically without invoking any LLM, producing an immutable `ExecutionManifest` and structured `TaskResult`. Each task MUST invoke one registered `(id, version)` operator, bind inputs exclusively via immutable `record_id` slots, pass typed `arguments`, and reject duplicate JSON keys, unknown operators, dynamic aliases, or schema-invalid inputs before kernel execution.

#### Scenario: Executing a valid single-task computation
- **WHEN** a caller submits a valid `TaskRequest` for one of the 13 registered namespaced operators with bound `inputs`, typed `arguments`, and `publish.ports`
- **THEN** the worker resolves the operator contract and immutable context, persists an `ExecutionManifest`, evaluates and verifies on a leased clean kernel, and returns a structured `TaskResult`

#### Scenario: Rejecting an unregistered operator or invalid parameters
- **WHEN** a task specifies an unregistered `(id, version)` operator, passes a dynamic alias such as `"latest:H"` in `inputs`, uses removed side-channels such as `define_function`, or omits required arguments
- **THEN** the worker rejects the task without acquiring a kernel and returns `execution_status: "validation_failed"` with a structured `reason_code` (such as `insufficient_parameters`) and `output_commit_status: "not_committed"`

### Requirement: Controlled expression whitelist without arbitrary code execution
The worker SHALL accept only closed, typed Minerva JSON AST nodes (`int`, `rational`, `approx`, `const`, `domain`, `sym`, `param`, `branch_param`, `input`, `call`, `apply`, `derivative_at`, `vector`, `row_vector`, `matrix`, `piecewise`) with declared `symbol_id`s, registered `call` constructors, non-empty tensor/space/basis consistency checks, lexical scope isolation, and isolated WL contexts (`Minerva\`S\`...`, `Minerva\`P\`...`, `Minerva\`Q\`...`). Arbitrary code or heads MUST be rejected.

#### Scenario: Blocking raw Wolfram code injection
- **WHEN** a task submits an unregistered `call` name, a banned Wolfram command, an undeclared `symbol_id`, an empty vector/matrix, or raw source text
- **THEN** the worker rejects the task during input validation before contacting the kernel pool

#### Scenario: Enforcing tensor dimensions, coordinate operations, and space/basis consistency
- **WHEN** a task multiplies incompatible matrix dimensions, mixes `mul` and `matmul`, combines tensors with conflicting `space_id` (even when `basis` is null) or mismatched declared `basis`, or treats unknown basis as compatible with a declared basis
- **THEN** the worker rejects the task before kernel execution

#### Scenario: Isolating symbol identities with underscore-free WL contexts
- **WHEN** a task declares two distinct `symbol_id`s sharing display name `x`, or a symbol colliding with Wolfram built-ins such as `D`, `E`, `I`, `C`, or `N`
- **THEN** the un-parser maps each `symbol_id` to an underscore-free isolated symbol (such as `Minerva\`S\`s0`) recorded in `ExecutionManifest`, and the parser restores the exact `symbol_id`s without pattern-syntax or built-in collisions

### Requirement: Five-dimension per-task resource budget enforcement
The worker SHALL enforce five hard upper bounds on every task: wall-clock time ≤ 120 seconds, working precision ≤ 64, matrix order ≤ 64, expression depth ≤ 32, and serialized output size ≤ 1 MiB. Callers MAY request tighter bounds via `limits`, MUST NOT exceed server hard caps, and condition-checking sub-budgets MUST fit within wall-clock time with expanded defaults and server-tightened effective limits recorded in `ExecutionManifest`.

#### Scenario: Static pre-execution budget violation
- **WHEN** a task requests `working_precision > 64`, a matrix with dimension `> 64`, an expression with AST depth `> 32`, or a `limits` cap exceeding server hard bounds
- **THEN** the worker fails the task before kernel execution and commits no partial session modifications

#### Scenario: Runtime wall-clock or output-size budget violation
- **WHEN** a task exceeds its effective wall-clock limit, condition sub-budget, or serialized output size limit during execution
- **THEN** the worker terminates the attempt with `timed_out` or `resource_exceeded`, returns `output_commit_status: "not_committed"`, and leaves all previously committed session records intact

#### Scenario: Expanding defaults without mutating canonical request identity
- **WHEN** a task omits optional `evaluation` or `limits` fields, or the server tightens runtime limits
- **THEN** fixed `defaults_version` values govern `request_hash` while resolved and server-tightened limits are persisted in `ExecutionManifest`

### Requirement: Operator-owned verification and canonical conclusions
The worker SHALL execute computation and operator-owned verification in the task's leased kernel per registry contract, separating `execution_status`, solver outcome (`computed`, `unevaluated`, `no_symbolic_solution_found`, `empty_solution_set`), `output_commit_status`, and per-record `acceptance_status` (`accepted`, `rejected`, `needs_review`) with `acceptance_basis` and multi-subject scoped `checks`. Tasks producing no output record MUST NOT fabricate record-level acceptance status.

#### Scenario: Symbolic identity verification succeeds
- **WHEN** an operator computes a result whose required symbolic check passes and whose generated conditions are proven satisfiable
- **THEN** the worker returns `execution_status: "succeeded"`, `output_commit_status: "committed"`, per-record `acceptance_status: "accepted"` with `acceptance_basis: "verification_passed"`, and a scoped `passed` check bound to all compared records

#### Scenario: Residual verification threshold enforcement
- **WHEN** an operator configured for residual back-substitution evaluates a candidate solution
- **THEN** the residual check returns `passed` if and only if the maximum absolute residual is `<= 1e-6` within the declared numeric scope, and `failed` otherwise (recording the candidate as `rejected`)

#### Scenario: Operator configured without verification
- **WHEN** an operator is configured as non-verifying (`not_run`) or a verification check cannot be decided (`unknown`)
- **THEN** the worker marks the output record `acceptance_status: "needs_review"` rather than `accepted`, preserving scope and reason without masquerading as verified

### Requirement: Symbolic PDE operator semantics
For `diffeq.pde@1`, the worker SHALL accept a single partial differential equation with its unknown `function_symbol`, independent variables, equation AST using controlled `apply`/`diff`/`derivative_at` nodes, and initial or boundary conditions, solving symbolically only and returning a structured `solution_set` supporting both `integration_constant` and `arbitrary_function` branch parameters with explicit `completeness`.

#### Scenario: Closed-form PDE solution passes back-substitution
- **WHEN** a `diffeq.pde@1` task yields a closed-form symbolic solution (including arbitrary function parameters such as `F(y)`) whose back-substitution satisfies verification
- **THEN** the worker returns `execution_status: "succeeded"`, `solver_outcome: "computed"`, an `accepted` `solution_set` record with explicit `branch_parameters`, and no leaked raw `C[1]` symbols

#### Scenario: PDE without closed-form symbolic solution
- **WHEN** Wolfram cannot produce a symbolic solution for a well-formed `diffeq.pde@1` task
- **THEN** the worker returns `execution_status: "succeeded"`, `solver_outcome: "no_symbolic_solution_found"` (or `"unevaluated"`), and `output_commit_status: "not_committed"` without falling back to numerical approximation or falsely claiming proof of non-existence

#### Scenario: PDE missing required conditions or inputs
- **WHEN** a `diffeq.pde@1` task lacks required initial/boundary conditions or mandatory arguments
- **THEN** the worker returns `execution_status: "validation_failed"` with `reason_code: "insufficient_parameters"` and `output_commit_status: "not_committed"`

### Requirement: Atomic session commit and failure safety
When executing inside a session, the worker SHALL resolve immutable context revisions, inputs, and reconstruction dependencies in a consistent snapshot, persist an immutable `ExecutionManifest` before releasing the database transaction, execute on a leased kernel outside any open transaction, and commit outputs, dependency edges, multi-subject checks, acceptance events, and task results in a single short atomic transaction. Failures or crashes MUST leave prior records intact.

#### Scenario: Failed or crashed task leaves prior session state intact
- **WHEN** Task 1 commits an accepted record in a session and Task 2 subsequently fails due to a budget limit, precondition block, or kernel crash
- **THEN** Task 2 returns `output_commit_status: "not_committed"` without modifying prior records, and Task 1's committed record remains intact and usable by Task 3

### Requirement: Bidirectional WXF semantic un-parse and parse
The worker SHALL un-parse validated Minerva ASTs into WL expression objects encoded as uncompressed WXF (`8:`) without concatenating Wolfram source strings, and SHALL parse single-layer `HoldComplete`-wrapped uncompressed WXF responses via a non-collapsing streaming parser into typed Minerva ASTs preserving big integers, rationals, lossless output `precision`/`accuracy`, `SeriesData`, `ConditionalExpression`, and `Piecewise`. All read-only display text MUST be generated on the host in Python.

#### Scenario: Lossless round-trip of exact integers, rationals, and approximate precision/accuracy
- **WHEN** an expression containing a >64-bit integer, an exact rational, and approximate values (including non-integer output precision or approximate zero accuracy) is un-parsed, evaluated, and parsed back
- **THEN** the parser restores exact `int`, `rational`, and lossless `approx` nodes without rounding precision to integers or corrupting values

#### Scenario: Enforcing single-layer system HoldComplete and rejecting malformed wrappers
- **WHEN** a WXF response contains zero layers of `HoldComplete`, double-wrapped `HoldComplete`, multi-argument `HoldComplete`, compressed `8C:` encoding, or a non-System symbol such as `Global\`HoldComplete`
- **THEN** the parser normalizes omitted-`System\`` WXF symbols per WXF specification and rejects the response as a protocol error without loop-stripping `ReleaseHold`

#### Scenario: Host-side display generation escapes names and never drops results
- **WHEN** a task completes and host Python formats read-only display text for mapped ASTs or unknown `engine_object`s
- **THEN** `display_name` is safely escaped rather than injected as raw LaTeX, unknown objects emit bounded structural summaries only, and any display formatting failure degrades gracefully without losing computed outputs

### Requirement: Controlled engine_object archival and non-collapsing WXF security
The worker SHALL separate archival storage, non-executing structural summary display, and kernel execution eligibility for `engine_object` payloads. Unmapped Wolfram heads MUST archive as `kind: "engine_object"` with zero consumer adapters by default (authorization governed strictly by server registry adapters, never payload self-declaration), and streaming WXF inspection MUST enforce pre-allocation byte, depth, node, and array-memory limits without using default lossy consumers.

#### Scenario: Unmapped Wolfram object is archived with zero consumer eligibility
- **WHEN** a computation returns a controlled Wolfram expression containing an unmapped head such as `Root`
- **THEN** the worker archives its raw WXF bytes as `kind: "engine_object"` with Python-only structural summary display and denies downstream operator execution unless a server-registered structural adapter explicitly permits it

#### Scenario: Enforcing pre-allocation DoS limits and non-collapsing WXF checks
- **WHEN** a WXF payload exceeds configured raw byte, nesting depth, structural node, or packed-array memory limits, or contains disallowed delayed rules or non-System symbols
- **THEN** the streaming WXF parser rejects it before full object allocation and before any kernel evaluation

### Requirement: Typed mathematical result contracts and restricted series semantics
The worker SHALL enforce typed result semantics across tasks: `calculus.series@1` outputs `kind: "series"` with explicit `series_semantics` (`analytic_taylor`, `formal_power_series`, `asymptotic_big_o`), reconstructing to native `SeriesData` only for whitelisted compatible operations; `linalg.eigensystem@1` outputs unordered multiplicity-grouped spectrum structures; equation solvers output `kind: "solution_set"` distinguishing proven empty solution sets (`branches: []`) from uncomputed failures.

#### Scenario: Restricted algebraic simplification preserves series remainder over common local neighborhood
- **WHEN** `calculus.series@1` produces a second-order expansion and `algebra.simplify@1` performs whitelisted addition, subtraction, multiplication, or coefficient simplification over a common local approach neighborhood
- **THEN** the worker reconstructs native `SeriesData`, propagates the remainder, and commits a `kind: "series"` record without silently truncating to an exact expression

#### Scenario: Rejecting unsound downstream series operations
- **WHEN** a caller submits `formal_power_series` to `calculus.limit@1`, or submits a `kind: "series"` record directly to `calculus.differentiate@1` or `algebra.substitute@1`, or attempts to self-declare `analytic_taylor` without positive analyticity criteria
- **THEN** the worker rejects the operation before kernel execution

#### Scenario: Proven empty solution set commits as valid mathematical record
- **WHEN** `algebra.solve@1` solves `x^2 + 1 == 0` over the real domain and proves the solution set empty
- **THEN** the worker commits a formal `kind: "solution_set"` record with `branches: []` and `solver_outcome: "empty_solution_set"`, distinct from `no_symbolic_solution_found`

#### Scenario: Degenerate eigensystem does not expose implicit branch ordering
- **WHEN** `linalg.eigensystem@1` computes a matrix with degenerate eigenvalues or reordered numeric spectrum
- **THEN** the committed record declares `ordering: "unordered"` and groups multiplicities with eigenspace bases so downstream callers cannot implicitly treat index 0 as a ground state

### Requirement: Bounded CAS-based three-valued condition and implication gating
Before running the main operator, the worker SHALL check assumption consistency via `SAT(A)` and operator obligations via `SAT(A ∧ ¬Q)` using sound Python rules and bounded clean-environment `Resolve`/`Reduce`/`FindInstance` queries (excluding `FullSimplify` from universal proof authority), enforcing branch/scope-aware domain extraction, principal `pow` vs real `surd`, joint `narrow_scope`, and `ConditionalExpression` gating.

#### Scenario: Blocking substitution that violates upstream validity condition
- **WHEN** Record 1 simplifies `sqrt(x^2)` to `x` under `x > 0` and Record 2 runs `algebra.substitute@1` with simultaneous symbol rule `x -> -1` referencing Record 1
- **THEN** `algebra.substitute@1` builds the transformed obligation `-1 > 0`, `SAT(A ∧ ¬(-1 > 0))` yields `not_implied`, and execution stops with `execution_status: "precondition_blocked"`

#### Scenario: Rejecting contradictory assumptions and indeterminate conditions
- **WHEN** a task provides contradictory assumptions such as `x > 0 ∧ x < 0`, or an undecidable condition query times out or falls outside supported fragments
- **THEN** `SAT(A)` returns `inconsistent` or `unknown` (with explicit reason such as `timeout` or `unsupported_fragment`) and default strict policy blocks execution

#### Scenario: Narrowing scope checks joint satisfiability across all inputs
- **WHEN** a task enables `policies.input_validity = "narrow_scope"` with two inputs valid under `x > 0` and `x < 0` respectively
- **THEN** the worker checks joint satisfiability of `A_task ∧ Q_1 ∧ Q_2`, detects `inconsistent`, and blocks execution rather than accepting inputs individually

#### Scenario: Preserving piecewise branch domains without polluting global validity
- **WHEN** an input contains a `piecewise` expression with `1/x` guarded by `x != 0` and `0` guarded by `x == 0`
- **THEN** domain extraction preserves `x != 0` inside its branch rather than falsely attaching a global `x != 0` domain constraint that excludes `x == 0`

#### Scenario: Preserving and checking top-level and nested ConditionalExpression conditions
- **WHEN** Wolfram returns a top-level, nested, or solution-branch `ConditionalExpression[expr, cond]`
- **THEN** the worker extracts `cond` at its proper scope, verifies `A_effective ∧ cond` satisfiability, accepts only if `satisfiable`, rejects if `inconsistent`, and marks `needs_review` if `unknown`

### Requirement: JCS canonicalization and layered content hashing
The worker SHALL canonicalize JSON using RFC 8785 (JCS) under a fixed `canonicalization_version` (`"minerva.jcs/1"`) and `defaults_version`, rejecting duplicate keys and computing three distinct SHA-256 hashes: `request_hash` (idempotency), `payload_hash` (raw WXF bytes or JCS payload), and `record_hash` (binding `payload_hash`, type, validity, relation, `series_semantics`, symbol map, and fixed reconstruction dependencies, excluding mutable acceptance status and checks).

#### Scenario: Two-step record_hash distinguishes identical bodies with different dependencies or validity
- **WHEN** two records share an identical expression or function body but differ in validity conditions or fixed reconstruction dependencies
- **THEN** they produce distinct `record_hash` values, while subsequent appended verification checks or acceptance updates do not alter `record_hash`
