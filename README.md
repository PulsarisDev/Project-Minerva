# Minerva

Deterministic Wolfram worker for the first version. It checks calculations. It does not read manuscripts or call a language model.

## License

Put the Wolfram `mathpass` file in `license/` at the repository root. That directory is gitignored. The root `.env` points Compose at it. A license is bound to the container hostname: set `WOLFRAM_LICENSE_HOSTNAME` to the hostname it was activated for, and recreate the container after any change. `minerva-compute` is only the compose placeholder, not a universal license hostname.

```bash
cp .env.example .env
# WOLFRAM_LICENSE_DIR=/absolute/path/to/Minerva/license
```

## Local development

```bash
cd backend
uv sync
uv run pytest -m "not wolfram"
.venv/bin/python examples/standalone_compute.py
```

`pytest -m "not wolfram"` is the local suite. It does not need a Wolfram process. Postgres must be running for the session tests; they use the `minerva_test` database and a private schema per test.

Optional Harness tests, still without the live engine:

```bash
cd backend
uv run pytest -m "postgres and not wolfram"
```

## Compute service

```bash
docker compose --env-file .env -f deploy/docker-compose.yml up -d --build
```

The service listens on `127.0.0.1:8080`. Set `WOLFRAM_LICENSE_HOSTNAME` in `.env` to the hostname the license was activated for before starting it. There is no second pool process and no internal 8088 port.

## Pool configuration

The compute process is the only owner of the Wolfram license capacity. `WOLFRAM_POOL_SIZE` is that owner's n, default 2, and 1 is supported. It is not a per-worker count. The service starts with `--workers 1`. `WEB_CONCURRENCY` or `UVICORN_WORKERS` above 1 is refused, so n is not multiplied by another process. HTTP comes up, then kernels warm. A failed start is retried at most 3 times, 180 seconds each, 2 seconds apart. The slot then stays unavailable until the process is restarted. The queue defaults to `2*n` waiting requests and 30 seconds; the wait does not consume the execution budget. Cleanup and exit confirmation each default to 5 seconds. `WOLFRAM_ENGINE_VERSION` and `WOLFRAM_SYSTEM_ID` must match the kernel that starts.

A successful result reports the kernel PID and the measured queue, evaluate, parse, and cleanup times. Decode and serialize happen inside the engine call and are left unset rather than reported as zero. The same PID on a later task, with no new cold start, is reuse. Cleanup failure is a pool fault event and a health `last_error`; it does not change the captured result.

## Compute API

`POST /api/v1/compute` runs one self-contained request on the process pool. `GET /` and `GET /api/operators` only list the registry. `POST /eval` and `POST /api/compute` are not routes. A request does not create a pool.

```json
{
  "schema_version": "minerva.compute-request/1",
  "operator": {"id": "algebra.simplify", "version": "1"},
  "arguments": {"expression": {"int": "2"}},
  "publish": {"ports": ["result"]}
}
```

| code | HTTP |
| --- | --- |
| malformed_json, duplicate_key | 400 |
| request_too_large | 413 |
| validation_failed, unsupported_configuration, manifest_invalid, replay_incompatible | 422 |
| queue_full, queue_timeout, pool_unavailable | 503 |
| execution_timeout | 504 |
| kernel_failed, protocol_error, internal_error, output_limit_exceeded | 500 |

Mathematical outcomes, including a blocked preparation or a rejected check, are HTTP 200. A dropped connection is not stored for later retrieval. Cleanup failure stays on pool health and does not change a result that was already captured.

## Standalone prepare / execute

A caller can prepare a manifest, save it, and execute it later without a Session or PostgreSQL connection. The example below uses a stand-in kernel result so it can run on a machine without Wolfram. It checks that assumptions, the symbol map, provenance, and an unmapped object's own WXF remain readable:

```bash
cd backend
.venv/bin/python examples/standalone_compute.py
```

## Kernel reuse and cleanup

A normal task runs inside one `Block`. That localizes `$Assumptions`, the task clock `minervaStarted`, and the derivative helpers `mdF`, `mdCand`, and `mdApprox`. Condition queries use their own `Block` with `$Assumptions = True`, so they do not keep the main computation's assumptions. The controlled program does not call `ClearAll` or `ClearSystemCache`. This is not a sandbox for arbitrary Wolfram code.

After the result bytes and any dynamic symbol map are saved, cleanup removes only `Minerva`Task<32 lowercase hex>`` and its `S`, `P`, `Q`, and `G` subcontexts. Any other prefix is rejected before `Remove`. A symbol in another task scope, or in `Global``, is left in place. An unknown object's own WXF is read back after that removal. The real-Engine check is `backend/tests/runtime/test_engine_cleanup.py`.

If cleanup cannot be confirmed, the math result that was already captured is still returned. The failure stays on the pool health error and the kernel is replaced. It is not reported as a failed calculation.

On the running n=1 service, derivative of `x^3` stayed `3 x^2` across a reused kernel process (PID 14). A fresh kernel evaluated the same derivative as `Times[3, Power[x, 2]]`. The reuse check did not restart the kernel between tasks.
