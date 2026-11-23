# Tasks

## 1. Project Scaffolding & Docker Compose Orchestration

- [x] 1.1 Initialize Python project structure (`pyproject.toml`, `src/minerva/`, `tests/`, `.gitignore`, `.env.example`) with core dependencies (`fastapi`, `uvicorn`, `pydantic`, `psycopg[binary]`, `httpx`, `pyyaml`, `jinja2`, `pytest`) and verify `uv sync` and `uv run pytest --collect-only` succeed cleanly
- [x] 1.2 Create `docker-compose.yml` orchestrating `postgres` (named volume `minerva_pgdata`, isolated dev & test database init) and `wolfram-pool` (non-root user, `cap_drop: [ALL]`, `no-new-privileges`, CPU/memory/PID limits, external `WOLFRAM_LICENSE_DIR` mount only, no host source/DB mounts, `127.0.0.1`-bound port) and verify `docker compose config` passes with zero errors

## 2. Unified Operator Registry & Read-Only Web Directory

- [x] 2.1 Author `registry/operators.yaml` declaring all 13 v1 operators (`simplify`, `substitute`, `differentiate`, `integrate`, `solve`, `linear_solve`, `eigensystem`, `series`, `limit`, `ode`, `extrema`, `fourier`, `pde`) with parameter specifications, Wolfram template identifiers, and built-in verification configurations, and verify YAML syntax parses cleanly
- [x] 2.2 Implement `minerva.registry` declarative loader, strict Pydantic schema validation (rejecting duplicates, missing templates, or missing verification config), and read-only lookup API; add unit tests in `tests/unit/test_registry.py` and verify `uv run pytest tests/unit/test_registry.py` passes
- [x] 2.3 Implement `minerva.web` FastAPI read-only operator directory (`GET /` server-rendered HTML and `GET /api/operators` JSON) wired exclusively to `minerva.registry` with zero runtime/kernel imports and no mutation routes; add unit tests in `tests/unit/test_web_directory.py` verifying exact registry-to-HTML/JSON parity and 405 rejection on `POST`/`PUT`/`DELETE`, and verify `uv run pytest tests/unit/test_web_directory.py` passes

## 3. Parameterized JSON IR, Whitelist AST & Static Budget Guard

- [x] 3.1 Implement `minerva.ir` task models (operator name, optional `session_id`, typed `inputs` supporting record refs `{"ref": ...}`, whitelisted `parameters`, optional `define_function`, optional `save_as`) and restricted math expression parser + AST validator enforcing the pure-math symbol/head whitelist and banning raw Wolfram commands (`Run`, `Import`, `Export`, `Get`, `Needs`, `ToExpression`, etc.)
- [x] 3.2 Implement static pre-execution budget guards in `minerva.ir` (`working_precision <= 64`, `matrix_order <= 64`, `expression_depth <= 32`) and deterministic AST-to-Wolfram emitter; add unit tests in `tests/unit/test_ir_and_budgets.py` covering injection blocking, malformed IR rejection, and static budget boundary cases, and verify `uv run pytest tests/unit/test_ir_and_budgets.py` passes

## 4. Persistent Session Harness on PostgreSQL

- [x] 4.1 Implement PostgreSQL schema initialization (`sessions`, `session_records`, `record_dependencies` with `(session_id, record_ref)` uniqueness and foreign keys) and `minerva.harness` repository using `psycopg` with isolated test-database / per-test schema pytest fixtures
- [x] 4.2 Implement Session Harness domain logic: session create/inspect/close, immutable versioned record commits with provenance and validity conditions, session-level shared physical assumption snapshots, whitelisted worker-constructed function record validation/storage, unverified/failed record gating, and strict cross-session isolation
- [x] 4.3 Add PostgreSQL-backed harness tests in `tests/harness/test_session_harness.py` verifying reference resolution with validity conditions, automatic shared assumption injection, version immutability (`v1` unchanged when `v2` created), whitelisted function storage and raw-code rejection, failed/unverified downstream gating, and cross-session rejection; verify `uv run pytest tests/harness/test_session_harness.py` passes against Docker Postgres without touching dev data

## 5. Pre-Warmed Wolfram Kernel Pool Runtime Container

- [x] 5.1 Implement `runtime/wolfram_pool/Dockerfile` (based on `wolframresearch/wolframengine`, non-root user, `wolframclient` + lightweight HTTP server, zero extra paclets) and `runtime/wolfram_pool/server.py` managing a configurable pre-warmed `WolframLanguageSession` pool (`WOLFRAM_POOL_SIZE`, default `2`) with `/health` and `/eval` endpoints
- [x] 5.2 Implement single-task exclusive kernel lease, inner `TimeConstrained` + outer hard process kill on wall-clock timeout (≤ 120s), UTF-8 serialized output cap (≤ 1 MiB), unconditional destroy-on-release, and asynchronous clean-kernel replenishment on normal exit, timeout, or crash
- [x] 5.3 Implement host-side `minerva.runtime` HTTP client and add runtime tests in `tests/runtime/test_kernel_pool.py` verifying configurable pool health, zero symbol leakage across consecutive tasks, concurrent lease isolation, wall-clock timeout cutoff, 1 MiB output-size cutoff, and automatic pool self-healing after forced kernel termination; verify `uv run pytest tests/runtime/test_kernel_pool.py` passes against Docker `wolfram-pool`

## 6. Deterministic Computation Worker & 13 Operator Pipelines

- [x] 6.1 Implement `minerva.worker` core orchestration pipeline (no LLM): registry lookup, session reference & shared-assumption resolution, whitelist & five-dimension budget enforcement, single-kernel Wolfram dispatch, canonical 5-status classification (`verified`, `failed`, `unverified`, `no_closed_form`, `insufficient_parameters`), and atomic PostgreSQL commit with zero partial writes on failure or kernel crash
- [x] 6.2 Implement Wolfram computation and operator-owned verification templates for algebra & calculus operators (`simplify`, `substitute`, `differentiate`, `integrate` including Gaussian and `DiracDelta` integrals, `series`, `limit`, `extrema`), plus 3–5 non-Planner pytest cases per operator in `tests/operators/test_algebra_calculus_operators.py`; verify `uv run pytest tests/operators/test_algebra_calculus_operators.py` passes
- [x] 6.3 Implement Wolfram computation and operator-owned verification templates for linear algebra, transform & differential equation operators (`solve`, `linear_solve`, `eigensystem`, `fourier`, `ode`, `pde` with symbolic-only `DSolve`, `no_closed_form`, and `insufficient_parameters` handling), plus 3–5 non-Planner pytest cases per operator in `tests/operators/test_equations_linalg_operators.py`; verify `uv run pytest tests/operators/test_equations_linalg_operators.py` passes
- [x] 6.4 Add multi-step Worker + Session Harness integration tests in `tests/harness/test_worker_sessions.py` verifying chained tasks referencing prior results/conditions/functions, shared assumption inheritance, failure/budget-overflow/kernel-crash non-corruption of prior committed records, and post-kernel-exit persistence; verify `uv run pytest tests/harness/test_worker_sessions.py` passes

## 7. End-to-End Pass-Line Acceptance & Local Bootstrap Docs

- [x] 7.1 Add concise local setup and acceptance instructions in `README.md` (external `WOLFRAM_LICENSE_DIR` setup, `docker compose up -d --build`, test DB isolation, running the full suite and read-only FastAPI directory) and verify the documented startup commands work end to end
- [x] 7.2 Execute the full v1 pass-line acceptance check (`uv run pytest`) against live `postgres` and `wolfram-pool` containers and verify all four acceptance groups pass: (1) 13 operators × 3–5 tests, (2) read-only directory parity, (3) Harness/Session behavior & isolation, and (4) Kernel pool isolation, five-dimension budgets, and crash recovery
