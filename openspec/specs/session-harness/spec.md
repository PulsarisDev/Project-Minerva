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
The system SHALL store each committed computation output, assumption set, or function definition as an immutable versioned record identified by a stable reference within its session, recording its value, validity conditions, verification status, and upstream dependency references. Updating a definition or assumption MUST create a new version without mutating earlier references.

#### Scenario: Updating context preserves earlier references
- **WHEN** a session adds or modifies a parameter assumption or function definition to produce version `v2`
- **THEN** the earlier reference `v1` continues to resolve to its original content and conditions, while `v2` resolves to the updated content

#### Scenario: Downstream task reads result and validity conditions
- **WHEN** a subsequent task in the same session references an earlier verified record
- **THEN** the harness supplies both the stored mathematical object and its recorded validity conditions, and records the upstream reference in the new task's provenance

### Requirement: Session-level shared physical assumptions
A session SHALL maintain an explicit set of shared physical assumptions (such as variable domains and parameter inequalities). Every task executed in that session MUST inherit the active session assumptions automatically, and the resulting record MUST record those assumptions in its validity conditions and provenance.

#### Scenario: Automatic assumption injection and provenance capture
- **WHEN** a session has active assumptions (for example `m > 0` and `hbar > 0`) and a task executes within that session without re-listing them
- **THEN** those assumptions are automatically applied during evaluation and attached to the committed record's validity conditions

### Requirement: Whitelisted worker-constructed function records
The system SHALL allow storing mathematical function definitions within a session only when constructed deterministically from whitelisted mathematical operations and symbols already declared in that session or task input. The harness MUST reject arbitrary Wolfram source code, unrestricted function names, options, or external package paths.

#### Scenario: Defining and referencing a whitelisted function
- **WHEN** a task defines a mathematical function using whitelisted operations and commits it as a verified session record
- **THEN** a subsequent task in the same session can invoke that function by record reference without re-entering its body

#### Scenario: Rejecting arbitrary Wolfram code in function definition
- **WHEN** a caller attempts to register a function containing raw Wolfram code, non-whitelisted symbols, or system/package calls
- **THEN** the harness rejects the definition before any kernel evaluation occurs and commits no record

### Requirement: Gating unverified and failed records from verified reuse
The system SHALL allow retaining records whose verification failed or did not produce a verified result as diagnostic evidence, but MUST prevent downstream tasks from referencing any non-verified record as a verified fact.

#### Scenario: Blocking downstream reference to a failed record
- **WHEN** a task references an earlier record whose verification status is `failed`, `unverified`, `no_closed_form`, or `insufficient_parameters` as a verified input
- **THEN** the system rejects the task before kernel evaluation and reports that the referenced record is not verified

### Requirement: Strict cross-session isolation
The system SHALL enforce strict isolation between distinct sessions. A task executing in one session MUST NOT read, reference, or merge records, assumptions, or functions belonging to any other session.

#### Scenario: Cross-session reference is rejected
- **WHEN** a task submitted to Session B includes a record reference belonging to Session A
- **THEN** the harness rejects the reference with an isolation error and does not expose Session A's content
