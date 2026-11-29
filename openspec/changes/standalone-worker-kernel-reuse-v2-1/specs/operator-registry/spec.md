# operator-registry Spec Delta

## MODIFIED Requirements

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

## ADDED Requirements

### Requirement: Declared numeric policies match executed methods
The registry SHALL identify versioned default numeric and verification policies with their applicability and supported overrides. Execution evidence MUST record actual precision, tolerance, samples and randomness where used, rather than a requested setting that was ignored. Unsupported overrides MUST be rejected; input precision metadata and fixed mandatory verification rules MUST remain effective.

#### Scenario: Default derivative checking is reported accurately
- **WHEN** derivative verification selects its existing default finite-difference precision and tolerance policy
- **THEN** the Manifest identifies that policy and the check records the actual selected settings and finite sample scope without advertising unsupported request overrides

#### Scenario: Unsupported configuration is not silently accepted
- **WHEN** a request asks an operator for a non-null working_precision, tolerance or seed override that its active contract does not support
- **THEN** preparation rejects it with unsupported_configuration before kernel use and identifies the unsupported field
