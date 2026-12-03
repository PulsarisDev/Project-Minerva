# operator-registry Specification

## Purpose

Defines the unified declarative catalog of mathematical physics operators, each specifying its parameter schema, Wolfram computation template, and built-in verification configuration, along with a strictly synchronized read-only directory view.

## Requirements

### Requirement: Unified declarative operator registry
The system SHALL maintain a single versioned registry of operators where each entry declares a unique `(id, version)` pair, description, typed argument schema, named typed output ports, condition-obligation and series-compatibility contracts, computation template, and built-in verification configuration. The registry MUST store declarative definitions only and MUST NOT execute computations.

#### Scenario: Loading the complete v1 operator set
- **WHEN** the registry is loaded at startup
- **THEN** it exposes the complete set of 13 contract-versioned (`"1"`) namespaced operators: `algebra.simplify`, `algebra.substitute`, `algebra.solve`, `calculus.differentiate`, `calculus.integrate`, `calculus.series`, `calculus.limit`, `calculus.extrema`, `linalg.linear_solve`, `linalg.eigensystem`, `diffeq.ode`, `diffeq.pde`, and `transform.fourier`

#### Scenario: Rejecting malformed or duplicate operator definitions
- **WHEN** the registry source contains duplicate `(id, version)` entries or an entry missing its argument schema, output port contract, condition contract, template, or verification configuration
- **THEN** loading MUST fail deterministically before the worker or directory becomes ready

#### Scenario: Operator entry exposes typed output ports and contracts
- **WHEN** a caller queries `linalg.eigensystem@1` or `calculus.series@1` from the registry
- **THEN** the entry declares its named output ports, output kinds, and semantic contracts (such as unordered spectrum with multiplicities or explicit `series_semantics` compatibility)

### Requirement: Operator-owned verification configuration
Each operator entry in the registry SHALL declare its own built-in verification configuration, including verification method, method version, evidence kind, scope, versioned default numeric policy and supported execution settings. Task requests MUST NOT inject custom `checks` or override or disable an operator's required verification rules.

#### Scenario: Inspecting operator verification policy
- **WHEN** a caller queries an operator entry from the registry
- **THEN** the returned entry includes the operator's fixed verification configuration, default numeric policy and supported-setting declarations, and the worker executes that configuration rather than caller-supplied checks

#### Scenario: Rejecting request-supplied verification overrides
- **WHEN** a task request attempts to supply custom `checks` or disable a required operator verification rule
- **THEN** request validation rejects the task before kernel execution

#### Scenario: Registry-driven extension without code fork
- **WHEN** a new operator entry conforming to the registry schema is added to the versioned registry source and the system reloads
- **THEN** the new operator becomes discoverable through both registry queries and the read-only directory without changing unrelated operators

### Requirement: Read-only web directory synchronized with registry
The system SHALL expose a read-only web directory without user authentication that displays every registered operator's namespaced ID, contract version, description, typed argument schema, output ports, and built-in verification summary directly from the registry. The directory MUST NOT invoke the Wolfram runtime and MUST NOT allow mutating operators via HTTP.

#### Scenario: Directory matches registry contents
- **WHEN** a user opens the operator directory page or queries its read-only JSON endpoint
- **THEN** the response displays all 13 namespaced operators with contract versions, descriptions, typed arguments, output ports, and verification configurations matching the active registry exactly

#### Scenario: Web mutation attempts are disallowed
- **WHEN** a client attempts to submit a create, update, or delete request for operators via the web directory
- **THEN** the system rejects the request and leaves the registry unchanged

### Requirement: Declared numeric policies match executed methods
The registry SHALL identify versioned default numeric and verification policies with their applicability and supported overrides. Execution evidence MUST record actual precision, tolerance, samples and randomness where used, rather than a requested setting that was ignored. Unsupported overrides MUST be rejected; input precision metadata and fixed mandatory verification rules MUST remain effective.

#### Scenario: Default derivative checking is reported accurately
- **WHEN** derivative verification selects its existing default finite-difference precision and tolerance policy
- **THEN** the Manifest identifies that policy and the check records the actual selected settings and finite sample scope without advertising unsupported request overrides

#### Scenario: Unsupported configuration is not silently accepted
- **WHEN** a request asks an operator for a non-null working_precision, tolerance or seed override that its active contract does not support
- **THEN** preparation rejects it with unsupported_configuration before kernel use and identifies the unsupported field
