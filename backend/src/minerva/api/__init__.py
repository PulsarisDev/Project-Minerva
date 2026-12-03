import asyncio
import json
import os
import sys
import threading
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse

from minerva.compute.adapters import InputAdaptationError, adapt_public_request
from minerva.compute.models import ComputeResponse, EngineEnvironment, ErrorInfo, ExecutionOutcome
from minerva.compute.numeric_policy import UnsupportedConfiguration
from minerva.ir.canonical import CanonicalError, parse_json_document
from minerva.registry import Registry, load_registry
from minerva.runtime.reuse_pool import PoolFault, ReusableKernelPool, create_kernel_pool
from minerva.runtime.wolfram_kernel import WolframKernel
from minerva.worker.standalone import ExecutionContext, StandaloneWorker


MAX_REQUEST_BYTES = 1_048_576
MAX_RESPONSE_BYTES = 16_777_216
HTTP_STATUS = {
    "malformed_json": 400, "duplicate_key": 400, "request_too_large": 413,
    "validation_failed": 422, "unsupported_configuration": 422,
    "manifest_invalid": 422, "replay_incompatible": 422,
    "queue_full": 503, "queue_timeout": 503, "pool_unavailable": 503,
    "execution_timeout": 504,
    "kernel_failed": 500, "protocol_error": 500, "internal_error": 500,
    "output_limit_exceeded": 500,
}


class _ExecutionGate:
    """Admit an execution before giving it a thread.

    The pool rejects only after a thread reaches its waiter list. Requests
    still sitting in the default executor are invisible to that limit, so the
    count here is the pool capacity plus its pending-waiter cap.
    """

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.held = 0

    def try_acquire(self) -> bool:
        if self.held >= self.limit:
            return False
        self.held += 1
        return True

    def release(self) -> None:
        self.held -= 1


def _execution_limit(pool: object) -> int | None:
    capacity = getattr(pool, "capacity", None)
    pending = getattr(pool, "max_pending", None)
    if isinstance(capacity, bool) or isinstance(pending, bool):
        return None
    if isinstance(capacity, int) and capacity >= 0 and isinstance(pending, int) and pending >= 0:
        return capacity + pending
    return None


def _failed_execution(request_id: str, manifest_hash: str, code: str, message: str):
    if code in {"queue_full", "queue_timeout", "pool_unavailable"}:
        status, stage = "not_executed", "queue"
    elif code == "cancelled":
        status, stage = "cancelled", "execution"
    elif code == "execution_timeout":
        status, stage = "timed_out", "execution"
    elif code == "output_limit_exceeded":
        status, stage = "resource_exceeded", "execution"
    else:
        status, stage = "engine_failed", "execution"
    error = ErrorInfo(code=code, stage=stage, message=message[:500])
    outcome = ExecutionOutcome(
        schema_version="minerva.outcome/1", request_id=request_id, attempt_id=None,
        manifest_hash=manifest_hash, phase="execution", execution_status=status,
        solver_outcome=None, error=error, outputs={}, checks=[], support=None,
        environment=None, effective_numeric_config={}, timings_ms={},
    )
    return outcome, error


async def _wait_for_execution(request: Request, execution: asyncio.Task, cancellation: threading.Event):
    while not execution.done():
        if await request.is_disconnected():
            cancellation.set()
        await asyncio.sleep(0.01)
    return await execution


async def _execute_after_async_lease(request, request_id, manifest, worker, pool, cancellation, acquire_async, respond):
    """Queue on the event loop, then use a thread only for the leased kernel call."""
    lease_call = asyncio.ensure_future(acquire_async(cancellation))
    try:
        while not lease_call.done():
            if await request.is_disconnected():
                cancellation.set()
                pool.wake()
            await asyncio.sleep(0.01)
        lease = await lease_call
    except asyncio.CancelledError:
        cancellation.set()
        pool.wake()
        lease_call.cancel()
        try:
            await lease_call
        except (asyncio.CancelledError, PoolFault):
            pass
        raise
    except PoolFault as exc:
        outcome, error = _failed_execution(request_id, manifest.manifest_hash, exc.code, str(exc))
        return respond(request_id, manifest=manifest, outcome=outcome, error=error)
    execution = None
    try:
        def execute_and_finish():
            return worker.execute(
                manifest,
                ExecutionContext(request_id=request_id, cancellation=cancellation),
                lease=lease,
            )
        execution = asyncio.create_task(asyncio.to_thread(execute_and_finish))
        outcome = await _wait_for_execution(request, execution, cancellation)
    except asyncio.CancelledError:
        cancellation.set()
        if execution is None:
            pool.release_unused(lease[0])
        raise
    return respond(request_id, manifest=manifest, outcome=outcome, error=outcome.error)


def create_app(registry: Registry, *, worker: StandaloneWorker | None = None,
               pool: ReusableKernelPool | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if pool is not None and hasattr(pool, "start"):
            pool.start()
        try:
            yield
        finally:
            if pool is not None and hasattr(pool, "close"):
                pool.close()

    app = FastAPI(lifespan=lifespan)
    gate = _ExecutionGate(limit) if (limit := _execution_limit(pool)) is not None else None

    def payload() -> list[dict]:
        return [operator.model_dump() for operator in registry.operators]

    @app.get("/api/operators")
    def operators() -> list[dict]:
        return payload()

    @app.get("/", response_class=HTMLResponse)
    def directory() -> str:
        rows = []
        for operator in registry.operators:
            arguments = ", ".join(
                f"{argument.name}{'*' if argument.required else ''}:{argument.type}"
                for argument in operator.arguments
            )
            ports = ", ".join(f"{port.name}:{','.join(port.kinds)}" for port in operator.ports)
            rows.append(
                "<li>"
                f"<strong>{operator.id}@{operator.version}</strong> — {operator.description} "
                f"[{arguments}] ports=[{ports}] "
                f"verification={operator.verification.method}/{operator.verification.evidence_kind}"
                "</li>"
            )
        return "<html><body><h1>Operators</h1><ul>" + "".join(rows) + "</ul></body></html>"

    @app.get("/health")
    async def health() -> dict:
        return pool.health() if pool is not None else {
            "status": "unavailable", "capacity": 0, "ready": 0, "busy": 0,
            "cleaning": 0, "replenishing": 0, "quarantined": 0,
            "unavailable_slots": 0, "pending": 0, "last_error": "pool_not_configured",
        }

    def respond(request_id: str, *, manifest=None, outcome=None, error: ErrorInfo | None = None) -> JSONResponse:
        response = ComputeResponse(
            schema_version="minerva.compute-response/1", request_id=request_id,
            manifest=manifest, outcome=outcome, error=error,
        )
        status = HTTP_STATUS.get(error.code, 500) if error is not None else 200
        material = response.model_dump(mode="json")
        encoded = json.dumps(material, ensure_ascii=False, separators=(",", ":"),
                             allow_nan=False).encode("utf-8")
        if len(encoded) > MAX_RESPONSE_BYTES:
            limit_error = ErrorInfo(code="output_limit_exceeded", stage="serialization",
                                    message="response exceeds byte limit")
            material = ComputeResponse(
                schema_version="minerva.compute-response/1", request_id=request_id,
                manifest=None, outcome=None, error=limit_error,
            ).model_dump(mode="json")
            status = 500
        return JSONResponse(material, status_code=status)

    @app.post("/api/v1/compute")
    async def compute(request: Request) -> JSONResponse:
        request_id = str(uuid.uuid4())
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > MAX_REQUEST_BYTES:
                return respond(request_id, error=ErrorInfo(
                    code="request_too_large", stage="validation", message="request exceeds byte limit"))
        try:
            raw = parse_json_document(body.decode("utf-8"), max_bytes=MAX_REQUEST_BYTES)
        except (UnicodeDecodeError, CanonicalError) as exc:
            code = "duplicate_key" if "duplicate key" in str(exc) else "malformed_json"
            return respond(request_id, error=ErrorInfo(code=code, stage="validation", message=str(exc)[:500]))
        if not isinstance(raw, dict):
            return respond(request_id, error=ErrorInfo(
                code="validation_failed", stage="validation", message="request must be an object"))
        try:
            frozen = adapt_public_request(raw, request_id=request_id)
        except UnsupportedConfiguration as exc:
            return respond(request_id, error=ErrorInfo(
                code="unsupported_configuration", stage="validation", field=exc.field,
                message=str(exc)[:500]))
        except InputAdaptationError as exc:
            return respond(request_id, error=ErrorInfo(
                code="validation_failed", stage="validation", message=str(exc)[:500]))
        if worker is None:
            return respond(request_id, error=ErrorInfo(
                code="pool_unavailable", stage="queue", message="compute worker not configured"))
        prepared = await asyncio.to_thread(worker.prepare, frozen)
        if prepared.status == "rejected":
            return respond(request_id, error=prepared.error)
        if prepared.status == "precondition_blocked":
            return respond(request_id, outcome=prepared.outcome)
        manifest = prepared.manifest
        if manifest is None:
            return respond(request_id, error=ErrorInfo(
                code="internal_error", stage="preparation", message="ready preparation has no manifest"))
        cancellation = threading.Event()
        acquire_async = getattr(pool, "acquire_async", None)
        if acquire_async is not None:
            return await _execute_after_async_lease(
                request, request_id, manifest, worker, pool, cancellation, acquire_async, respond,
            )
        if gate is not None and not gate.try_acquire():
            outcome, error = _failed_execution(
                request_id, manifest.manifest_hash, "queue_full", "waiting queue is full",
            )
            return respond(request_id, manifest=manifest, outcome=outcome, error=error)
        loop = asyncio.get_running_loop()

        def execute_and_finish():
            try:
                return worker.execute(
                    prepared.manifest,
                    ExecutionContext(request_id=request_id, cancellation=cancellation),
                )
            finally:
                # Pools without async leases still occupy a thread for the whole call.
                # Keep the admission until that thread returns.
                if gate is not None:
                    loop.call_soon_threadsafe(gate.release)

        try:
            execution = asyncio.create_task(asyncio.to_thread(execute_and_finish))
        except BaseException:
            if gate is not None:
                gate.release()
            raise
        try:
            outcome = await _wait_for_execution(request, execution, cancellation)
        except asyncio.CancelledError:
            cancellation.set()
            raise
        return respond(request_id, manifest=prepared.manifest, outcome=outcome, error=outcome.error)

    return app


def _refuse_extra_workers() -> None:
    """One process owns the kernel pool. Extra workers would multiply n."""
    counts: list[str] = []
    for name in ("WEB_CONCURRENCY", "UVICORN_WORKERS"):
        raw = os.environ.get(name)
        if raw is not None:
            counts.append(raw)
    argv = sys.argv[1:]
    for index, arg in enumerate(argv):
        if arg == "--workers" and index + 1 < len(argv):
            counts.append(argv[index + 1])
        elif arg.startswith("--workers="):
            counts.append(arg.split("=", 1)[1])
    for raw in counts:
        try:
            count = int(raw)
        except ValueError as exc:
            raise RuntimeError("the compute service accepts only one web worker") from exc
        if count != 1:
            raise RuntimeError("the compute service accepts only one web worker")


def app() -> FastAPI:
    _refuse_extra_workers()
    root = Path(os.environ.get("MINERVA_REGISTRY_PATH") or
                Path(__file__).resolve().parents[3] / "registry" / "operators.yaml")
    version = os.environ["WOLFRAM_ENGINE_VERSION"]
    system_id = os.environ["WOLFRAM_SYSTEM_ID"]
    environment = EngineEnvironment(engine_version=version, system_id=system_id)
    capacity = int(os.environ.get("WOLFRAM_POOL_SIZE", "2"))
    pool = create_kernel_pool(WolframKernel, size=capacity, environment=environment)
    registry = load_registry(root)
    worker = StandaloneWorker(registry, environment=environment, pool=pool)
    return create_app(registry, worker=worker, pool=pool)
