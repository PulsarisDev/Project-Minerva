## MODIFIED Requirements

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
