# operator-registry Specification

## Purpose

Defines the unified declarative catalog of mathematical physics operators, each specifying its parameter schema, Wolfram computation template, and built-in verification configuration, along with a strictly synchronized read-only directory view.

## Requirements

### Requirement: Unified declarative operator registry
The system SHALL maintain a single versioned registry of operators in which each entry declares a unique operator name, a human-readable description, a parameter specification, a Wolfram computation template, and a built-in verification configuration. The registry MUST store declarative definitions only and MUST NOT execute computations.

#### Scenario: Loading the complete v1 operator set
- **WHEN** the registry is loaded at startup
- **THEN** it exposes exactly 13 operators: `simplify`, `substitute`, `differentiate`, `integrate`, `solve`, `linear_solve`, `eigensystem`, `series`, `limit`, `ode`, `extrema`, `fourier`, and `pde`

#### Scenario: Rejecting malformed or duplicate operator definitions
- **WHEN** the registry source contains duplicate operator names or an entry missing its parameter specification, Wolfram template, or verification configuration
- **THEN** loading MUST fail deterministically before the worker or directory becomes ready

### Requirement: Operator-owned verification configuration
Each operator entry in the registry SHALL declare its own verification mode (such as back-substitution residual, symbolic identity, or unverified). Task requests MUST NOT override or inject custom verification rules outside the operator configuration.

#### Scenario: Inspecting operator verification policy
- **WHEN** a caller queries an operator entry from the registry
- **THEN** the returned entry includes the operator's fixed verification configuration, and the worker uses that configuration rather than caller-supplied verification logic

#### Scenario: Registry-driven extension without code fork
- **WHEN** a new operator entry conforming to the registry schema is added to the versioned registry source and the system reloads
- **THEN** the new operator becomes discoverable through both registry queries and the read-only directory without changing unrelated operators

### Requirement: Read-only web directory synchronized with registry
The system SHALL expose a read-only web directory without user authentication that displays every registered operator's name, description, and parameter specification directly from the registry. The directory MUST NOT invoke the Wolfram runtime and MUST NOT allow creating, editing, or deleting operators through the web interface.

#### Scenario: Directory matches registry contents
- **WHEN** a user opens the operator directory page
- **THEN** the page displays all 13 registered operators with names, descriptions, and parameter specifications matching the active registry exactly

#### Scenario: Web mutation attempts are disallowed
- **WHEN** a client attempts to submit a create, update, or delete request for operators via the web directory
- **THEN** the system rejects the request and leaves the registry unchanged
