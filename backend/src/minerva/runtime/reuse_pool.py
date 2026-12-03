"""Exclusive, bounded leases of reusable Wolfram kernels."""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

from minerva.compute.models import EngineEnvironment
from minerva.ir.wxf_reader import WXFError, read_wxf

_LOGGER = logging.getLogger("minerva.runtime.pool")
_CONTEXT_KEYS = ("request_id", "attempt_id", "manifest_hash")
_TIMING_KEYS = (
    "queue", "decode", "evaluate", "serialize", "parse", "cleanup",
    "terminate", "cold_start", "total",
)


class PoolFault(Exception):
    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


@dataclass
class _Slot:
    index: int
    generation: int = 0
    state: str = "unavailable"
    kernel: Any = None
    last_error: str | None = None
    pending_kernel: Any = None
    retired_generation: int = -1
    cold_start_ms: float | None = None
    completed_uses: int = 0
    holder: object | None = None


class _Lease:
    """One grant of a slot. Releasing it does nothing after that grant ends."""

    def __init__(self, slot: _Slot, token: object) -> None:
        self.slot = slot
        self.token = token


@dataclass
class _Waiter:
    queued_at: float
    deadline: float
    cancellation: threading.Event | None
    loop: asyncio.AbstractEventLoop | None
    future: asyncio.Future | None = None
    event: threading.Event = field(default_factory=threading.Event)
    slot: _Slot | None = None
    lease: _Lease | None = None
    queue_ms: float | None = None
    error: PoolFault | None = None
    done: bool = False


def _supervised(
    call: Callable[[], Any], timeout_ms: int, clock: Callable[[], float],
    cancellation: threading.Event | None = None,
    on_late_result: Callable[[Any], None] | None = None,
) -> Any:
    done = threading.Event()
    result: dict[str, Any] = {}
    state_lock = threading.Lock()
    state = {"finished": False, "abandoned": False, "accepted": False, "claimed": False}

    def dispatch_late() -> None:
        with state_lock:
            if (not state["finished"] or not state["abandoned"] or state["accepted"]
                    or state["claimed"] or "value" not in result or on_late_result is None):
                return
            state["claimed"] = True
            value = result["value"]
        threading.Thread(target=lambda: on_late_result(value), daemon=True).start()

    def invoke() -> None:
        try:
            value = call()
        except BaseException as exc:
            with state_lock:
                result["error"] = exc
                state["finished"] = True
            done.set()
            return
        with state_lock:
            result["value"] = value
            state["finished"] = True
            if not state["abandoned"]:
                state["accepted"] = True
        done.set()
        dispatch_late()

    threading.Thread(target=invoke, daemon=True).start()
    deadline = clock() + timeout_ms / 1000
    while True:
        fault: PoolFault | None = None
        with state_lock:
            if state["accepted"]:
                return result.get("value")
            if state["finished"] and "error" in result:
                raise result["error"]
            cancelled = cancellation is not None and cancellation.is_set()
            remaining = deadline - clock()
            if cancelled or remaining <= 0:
                state["abandoned"] = True
                fault = PoolFault("cancelled" if cancelled else "execution_timeout")
        if fault is not None:
            dispatch_late()
            raise fault
        done.wait(min(0.01, remaining))


def create_kernel_pool(factory: Callable[[], Any], *, size: int = 2, environment: EngineEnvironment, **limits: Any) -> "ReusableKernelPool":
    """The only in-process kernel pool. Callers inject the kernel factory."""
    return ReusableKernelPool(factory, size=size, environment=environment, **limits)


class ReusableKernelPool:
    def __init__(
        self, factory: Callable[[], Any], *, size: int = 2,
        environment: EngineEnvironment,
        max_pending: int | None = None, queue_timeout_ms: int = 30_000,
        cleanup_timeout_ms: int = 5_000, terminate_timeout_ms: int = 5_000,
        startup_timeout_ms: int = 180_000, max_start_attempts: int = 3,
        retry_interval_ms: int = 2_000, clock: Callable[[], float] | None = None,
    ) -> None:
        if isinstance(size, bool) or not isinstance(size, int) or size < 1:
            raise ValueError("pool size must be positive")
        self.factory = factory
        self.environment = environment
        self.capacity = size
        self.max_pending = 2 * size if max_pending is None else max_pending
        self.queue_timeout_ms = queue_timeout_ms
        self.cleanup_timeout_ms = cleanup_timeout_ms
        self.terminate_timeout_ms = terminate_timeout_ms
        self.startup_timeout_ms = startup_timeout_ms
        self.max_start_attempts = max_start_attempts
        self.retry_interval_ms = retry_interval_ms
        if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0
               for value in (self.max_pending, queue_timeout_ms, cleanup_timeout_ms,
                             terminate_timeout_ms, startup_timeout_ms, max_start_attempts)):
            raise ValueError("pool limits must be positive integers")
        if isinstance(retry_interval_ms, bool) or not isinstance(retry_interval_ms, int) or retry_interval_ms < 0:
            raise ValueError("retry interval must be nonnegative")
        self._clock = clock or time.monotonic
        self._condition = threading.Condition()
        self._slots = [_Slot(index) for index in range(size)]
        self._waiters: deque[object] = deque()
        self._events: deque[dict[str, Any]] = deque(maxlen=100)
        self._started = False
        self._closed = False

    def start(self) -> None:
        with self._condition:
            if self._started:
                return
            self._started = True
            for slot in self._slots:
                slot.state = "starting"
                slot.generation += 1
                self._spawn_start(slot, slot.generation)

    def _spawn_start(self, slot: _Slot, generation: int) -> None:
        threading.Thread(target=self._start_slot, args=(slot, generation), daemon=True).start()

    def _reap(self, kernel: Any) -> bool:
        if kernel is None:
            return True
        try:
            confirmed = _supervised(
                lambda: kernel.terminate(timeout_ms=self.terminate_timeout_ms),
                self.terminate_timeout_ms, clock=self._clock,
            )
        except BaseException:
            return False
        return confirmed is True

    def _start_failure_can_retry(
        self, slot: _Slot, generation: int, kernel: Any, message: str, *,
        exit_known_unconfirmed: bool, unconfirmed_message: str = "startup_exit_unconfirmed",
    ) -> bool:
        if exit_known_unconfirmed and kernel is None:
            with self._condition:
                if slot.generation == generation and not self._closed:
                    slot.state = "quarantined"
                    slot.last_error = unconfirmed_message
                    self._notify()
            return False
        confirmed = self._reap(kernel)
        with self._condition:
            if slot.generation != generation:
                return False
            slot.last_error = message[:500]
            if not confirmed:
                slot.kernel = kernel
                slot.pending_kernel = None
                slot.state = "quarantined"
                slot.last_error = unconfirmed_message
                self._notify()
                return False
            slot.kernel = None
            if self._closed:
                slot.state = "unavailable"
                self._notify()
                return False
        return True

    def _start_slot(self, slot: _Slot, generation: int) -> None:
        cycle_started = self._clock()
        for attempt in range(self.max_start_attempts):
            try:
                kernel = _supervised(
                    self.factory, self.startup_timeout_ms, clock=self._clock,
                    on_late_result=lambda value, slot=slot, generation=generation: (
                        self._late_start(slot, generation, value)
                    ),
                )
            except PoolFault:
                with self._condition:
                    if slot.generation != generation or slot.state != "starting":
                        return
                    pending = slot.pending_kernel
                    slot.pending_kernel = None
                    slot.state = "quarantined"
                    slot.last_error = "startup_unconfirmed"
                    self._notify()
                if pending is not None:
                    self._finish_late_start(slot, generation, pending)
                return
            except BaseException as exc:
                attached = getattr(exc, "kernel", None)
                reported = getattr(exc, "exit_confirmed", None)
                if reported is True:
                    attached = None
                if not self._start_failure_can_retry(
                    slot, generation, attached, str(exc),
                    exit_known_unconfirmed=reported is False,
                ):
                    return
                if attempt + 1 < self.max_start_attempts:
                    time.sleep(self.retry_interval_ms / 1000)
                continue
            try:
                actual = EngineEnvironment.model_validate(kernel.environment)
            except Exception as exc:
                if not self._start_failure_can_retry(
                    slot, generation, kernel, str(exc), exit_known_unconfirmed=False,
                ):
                    return
                if attempt + 1 < self.max_start_attempts:
                    time.sleep(self.retry_interval_ms / 1000)
                continue
            if actual != self.environment:
                if not self._start_failure_can_retry(
                    slot, generation, kernel, "environment_mismatch",
                    exit_known_unconfirmed=False,
                    unconfirmed_message="environment_mismatch_exit_unconfirmed",
                ):
                    return
                if attempt + 1 < self.max_start_attempts:
                    time.sleep(self.retry_interval_ms / 1000)
                continue
            with self._condition:
                if slot.generation != generation or self._closed:
                    try:
                        kernel.terminate(timeout_ms=self.terminate_timeout_ms)
                    except BaseException:
                        pass
                    return
                slot.kernel = kernel
                slot.state = "ready"
                slot.cold_start_ms = (self._clock() - cycle_started) * 1000
                slot.completed_uses = 0
                self._notify()
            self._emit("ready", slot=slot, generation=generation, pid=getattr(kernel, "pid", None),
                       timings={"cold_start": slot.cold_start_ms})
            return
        exhausted = False
        reason = None
        with self._condition:
            if slot.generation == generation and not self._closed and slot.state == "starting":
                slot.state = "unavailable"
                exhausted = True
                reason = slot.last_error
                self._notify()
        if exhausted:
            self._emit("unavailable", slot=slot, generation=generation, pid=None,
                       reason=reason or "start_exhausted")

    def _late_start(self, slot: _Slot, generation: int, kernel: Any) -> None:
        with self._condition:
            if slot.generation != generation:
                return
            if slot.state == "starting":
                slot.pending_kernel = kernel
                return
            if slot.state != "quarantined":
                return
        self._finish_late_start(slot, generation, kernel)

    def _finish_late_start(self, slot: _Slot, generation: int, kernel: Any) -> None:
        confirmed = self._reap(kernel)
        with self._condition:
            if slot.generation != generation or slot.state != "quarantined":
                return
            slot.pending_kernel = None
            if confirmed:
                slot.kernel = None
                slot.state = "unavailable"
                slot.last_error = "startup_timeout"
            else:
                slot.kernel = kernel
                slot.last_error = "startup_late_exit_unconfirmed"
            self._notify()

    def slots(self) -> list[dict[str, Any]]:
        with self._condition:
            return [
                {"index": slot.index, "state": slot.state, "generation": slot.generation,
                 "pid": getattr(slot.kernel, "pid", None)}
                for slot in self._slots
            ]

    def diagnostics(self) -> list[dict[str, Any]]:
        with self._condition:
            return [dict(event) for event in self._events]

    def _emit(
        self, event: str, *, slot: _Slot, generation: int, pid: Any,
        reason: str | None = None, reused: bool | None = None,
        timings: dict[str, Any] | None = None, context: dict[str, str] | None = None,
    ) -> None:
        record: dict[str, Any] = {
            "event": str(event)[:80], "slot": slot.index, "generation": generation, "pid": pid,
        }
        if reason is not None:
            record["reason"] = str(reason)[:500]
        if reused is not None:
            record["reused"] = reused
        if timings is not None:
            record["timings_ms"] = {
                key: timings[key] for key in _TIMING_KEYS
                if key in timings and (
                    timings[key] is None or isinstance(timings[key], (int, float))
                    and not isinstance(timings[key], bool)
                )
            }
        if context:
            for key in _CONTEXT_KEYS:
                value = context.get(key)
                if isinstance(value, str) and value:
                    record[key] = value[:128]
        with self._condition:
            self._events.append(record)
        _LOGGER.info(
            "pool_event %s slot=%s generation=%s pid=%s",
            record["event"], record["slot"], record["generation"], record["pid"],
        )

    def health(self) -> dict[str, Any]:
        with self._condition:
            counts = {name: sum(slot.state == name for slot in self._slots) for name in (
                "ready", "leased", "cleaning", "starting", "retiring", "quarantined", "unavailable")}
            active = counts["ready"] + counts["leased"] + counts["cleaning"]
            if active == self.capacity:
                status = "available"
            elif active:
                status = "degraded"
            elif counts["starting"] or counts["retiring"]:
                status = "starting"
            else:
                status = "unavailable"
            return {
                "status": status, "capacity": self.capacity, "ready": counts["ready"],
                "busy": counts["leased"], "cleaning": counts["cleaning"],
                "replenishing": counts["starting"] + counts["retiring"],
                "quarantined": counts["quarantined"], "unavailable_slots": counts["unavailable"],
                "pending": len(self._waiters),
                "last_error": next((slot.last_error for slot in reversed(self._slots) if slot.last_error), None),
            }

    def _notify(self) -> None:
        self._pump_locked()
        self._condition.notify_all()

    def _recoverable_locked(self) -> bool:
        return any(slot.state in {"ready", "leased", "cleaning", "starting", "retiring"}
                   for slot in self._slots)

    def _finish_locked(self, waiter: _Waiter, *, error: PoolFault | None = None,
                       lease: _Lease | None = None, queue_ms: float | None = None) -> None:
        if waiter.done:
            return
        waiter.done = True
        try:
            self._waiters.remove(waiter)
        except ValueError:
            pass
        waiter.error = error
        waiter.lease = lease
        waiter.slot = None if lease is None else lease.slot
        waiter.queue_ms = queue_ms
        waiter.event.set()
        future = waiter.future
        loop = waiter.loop
        if future is not None and loop is not None:
            def deliver() -> None:
                if future.done():
                    return
                if error is not None:
                    future.set_exception(error)
                else:
                    future.set_result((lease, queue_ms))
            try:
                on_loop = asyncio.get_running_loop() is loop
            except RuntimeError:
                on_loop = False
            if on_loop:
                deliver()
            else:
                loop.call_soon_threadsafe(deliver)
        self._condition.notify_all()

    def _pump_locked(self) -> None:
        while self._waiters:
            if self._closed:
                self._finish_locked(self._waiters[0], error=PoolFault("pool_unavailable", "pool closed"))
                continue
            head = self._waiters[0]
            if head.cancellation is not None and head.cancellation.is_set():
                self._finish_locked(head, error=PoolFault("cancelled"))
                continue
            if self._clock() >= head.deadline:
                self._finish_locked(head, error=PoolFault("queue_timeout"))
                continue
            if not self._recoverable_locked():
                self._finish_locked(head, error=PoolFault("pool_unavailable"))
                continue
            slot = next((item for item in self._slots if item.state == "ready"), None)
            if slot is not None:
                token = object()
                slot.holder = token
                slot.state = "leased"
                self._finish_locked(
                    head, lease=_Lease(slot, token),
                    queue_ms=(self._clock() - head.queued_at) * 1000,
                )
                continue
            pending = next((
                waiter for waiter in self._waiters
                if (waiter.cancellation is not None and waiter.cancellation.is_set())
                or self._clock() >= waiter.deadline
            ), None)
            if pending is None:
                return
            if pending.cancellation is not None and pending.cancellation.is_set():
                self._finish_locked(pending, error=PoolFault("cancelled"))
            else:
                self._finish_locked(pending, error=PoolFault("queue_timeout"))

    def _begin_wait(self, cancellation: threading.Event | None,
                    loop: asyncio.AbstractEventLoop | None) -> _Waiter:
        with self._condition:
            if not self._started:
                raise PoolFault("pool_unavailable", "pool not started")
            self._pump_locked()
            if len(self._waiters) >= self.max_pending:
                raise PoolFault("queue_full")
            now = self._clock()
            waiter = _Waiter(
                queued_at=now, deadline=now + self.queue_timeout_ms / 1000,
                cancellation=cancellation, loop=loop,
                future=loop.create_future() if loop is not None else None,
            )
            self._waiters.append(waiter)
            self._pump_locked()
            return waiter

    def _acquire(self, cancellation: threading.Event | None) -> tuple[_Lease, float]:
        waiter = self._begin_wait(cancellation, loop=None)
        while not waiter.done:
            remaining = waiter.deadline - self._clock()
            waiter.event.wait(min(0.01, remaining) if remaining > 0 else 0.01)
            with self._condition:
                if not waiter.done:
                    self._pump_locked()
        if waiter.error is not None:
            raise waiter.error
        if waiter.lease is None or waiter.queue_ms is None:
            raise PoolFault("pool_unavailable", "lease ended without a kernel")
        return waiter.lease, waiter.queue_ms

    async def acquire_async(self, cancellation: threading.Event | None) -> tuple[_Lease, float]:
        """Wait for a kernel lease without occupying an execution thread."""
        loop = asyncio.get_running_loop()
        waiter = self._begin_wait(cancellation, loop=loop)
        try:
            await asyncio.wait(
                {waiter.future}, timeout=max(0.0, waiter.deadline - self._clock()),
            )
        except asyncio.CancelledError:
            with self._condition:
                if not waiter.done:
                    self._finish_locked(waiter, error=PoolFault("cancelled"))
            if waiter.future is not None and waiter.future.done() and not waiter.future.cancelled():
                waiter.future.exception()
            if waiter.lease is not None and waiter.error is None:
                self.release_unused(waiter.lease)
            raise
        if not waiter.done:
            with self._condition:
                if not waiter.done:
                    self._finish_locked(waiter, error=PoolFault("queue_timeout"))
        if waiter.future is not None and waiter.future.done() and not waiter.future.cancelled():
            waiter.future.exception()
        if waiter.lease is not None and waiter.error is None:
            return waiter.lease, waiter.queue_ms or 0.0
        raise waiter.error or PoolFault("queue_timeout")

    def wake(self) -> None:
        """Re-check queued cancellations and deadlines."""
        with self._condition:
            self._notify()

    def _claim(self, lease: _Lease) -> _Slot:
        """Evaluation takes the lease. The caller's unused-release token no longer matches."""
        with self._condition:
            slot = lease.slot
            if slot.holder is not lease.token or slot.state != "leased":
                raise PoolFault("protocol_error", "lease is no longer current")
            slot.holder = object()
            return slot

    def release_unused(self, lease: _Lease) -> None:
        """Return a lease that has not been handed to evaluation."""
        with self._condition:
            if not isinstance(lease, _Lease):
                return
            slot = lease.slot
            if slot.holder is not lease.token or slot.state != "leased":
                return
            slot.holder = None
            slot.state = "ready"
            self._notify()

    def evaluate(
        self, payload: bytes, *, wall_time_ms: int, max_output_bytes: int,
        scope: str, validator: Callable[[bytes], Any],
        cancellation: threading.Event | None, diagnostic: dict[str, Any] | None = None,
        lease: tuple[_Lease, float] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(payload, bytes) or not payload.startswith(b"8:") or payload.startswith(b"8C"):
            raise PoolFault("protocol_error", "uncompressed WXF bytes required")
        if len(payload) > 1_048_576:
            raise PoolFault("protocol_error", "input WXF exceeds byte limit")
        if re.fullmatch(r"Minerva`Task[0-9a-f]{32}`", scope) is None:
            raise PoolFault("protocol_error", "invalid task scope")
        try:
            read_wxf(payload)
        except WXFError as exc:
            raise PoolFault("protocol_error", str(exc)) from exc
        if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0
               for value in (wall_time_ms, max_output_bytes)):
            raise PoolFault("protocol_error", "invalid execution limits")
        context = {}
        if isinstance(diagnostic, dict):
            for key in _CONTEXT_KEYS:
                value = diagnostic.get(key)
                if isinstance(value, str) and value:
                    context[key] = value[:128]
        if lease is None:
            handle, queue_ms = self._acquire(cancellation)
        else:
            handle, queue_ms = lease
        slot = self._claim(handle)
        kernel = slot.kernel
        with self._condition:
            generation = slot.generation
            reused = slot.completed_uses > 0
            cold_start = None if reused else slot.cold_start_ms
        pid = getattr(kernel, "pid", None)

        def run() -> tuple[bytes, Any, float, float]:
            evaluate_started = self._clock()
            raw = kernel.evaluate(payload, timeout_ms=wall_time_ms)
            evaluate_ms = (self._clock() - evaluate_started) * 1000
            if not isinstance(raw, bytes):
                raise PoolFault("protocol_error", "kernel returned non-bytes")
            if len(raw) > max_output_bytes:
                raise PoolFault("output_limit_exceeded")
            parse_started = self._clock()
            try:
                parsed = validator(raw)
            except BaseException as exc:
                raise PoolFault("protocol_error", str(exc)[:500]) from exc
            return raw, parsed, evaluate_ms, (self._clock() - parse_started) * 1000

        try:
            raw, parsed, evaluate_ms, parse_ms = _supervised(
                run, wall_time_ms, self._clock, cancellation,
            )
        except PoolFault as exc:
            self._retire(slot, exc.code, context)
            raise
        except BaseException as exc:
            self._retire(slot, "kernel_failed", context)
            raise PoolFault("kernel_failed", str(exc)[:500]) from exc
        with self._condition:
            if slot.state == "leased":
                slot.state = "cleaning"
                self._notify()
        cleanup_start = self._clock()
        cleanup_reason = None
        try:
            confirmed = _supervised(lambda: kernel.cleanup(scope, timeout_ms=self.cleanup_timeout_ms),
                                    self.cleanup_timeout_ms, clock=self._clock)
            if confirmed is not True:
                raise PoolFault("cleanup_failed")
        except BaseException as exc:
            cleanup_reason = ("cleanup_timeout" if isinstance(exc, PoolFault)
                              and exc.code == "execution_timeout" else "cleanup_failed")
            self._retire(slot, cleanup_reason, context)
        else:
            with self._condition:
                if slot.state == "cleaning":
                    slot.completed_uses += 1
                    slot.state = "ready"
                    self._notify()
        timings = {
            "queue": queue_ms, "decode": None, "evaluate": evaluate_ms, "serialize": None,
            "parse": parse_ms, "cleanup": (self._clock() - cleanup_start) * 1000,
            "terminate": None, "cold_start": cold_start,
        }
        timings["total"] = queue_ms + evaluate_ms + parse_ms + timings["cleanup"]
        if cleanup_reason is None:
            self._emit("completed", slot=slot, generation=generation, pid=pid, reused=reused,
                       timings=timings, context=context)
        return {
            "wxf": raw, "parsed": parsed, "environment": kernel.environment,
            "pid": pid, "reused": reused, "timings_ms": timings,
        }

    def _retire(self, slot: _Slot, reason: str, context: dict[str, str] | None = None) -> None:
        with self._condition:
            if slot.retired_generation == slot.generation or slot.state in {
                    "retiring", "quarantined", "unavailable"}:
                return
            slot.retired_generation = slot.generation
            slot.state = "retiring"
            slot.last_error = str(reason)[:500]
            generation = slot.generation
            pid = getattr(slot.kernel, "pid", None)
            self._notify()
        self._emit("fault", slot=slot, generation=generation, pid=pid, reason=reason, context=context)
        threading.Thread(
            target=self._terminate_and_replace, args=(slot, generation, context), daemon=True,
        ).start()

    def _terminate_and_replace(
        self, slot: _Slot, generation: int, context: dict[str, str] | None = None,
    ) -> None:
        kernel = slot.kernel
        started = self._clock()
        try:
            confirmed = _supervised(lambda: kernel.terminate(timeout_ms=self.terminate_timeout_ms),
                                    self.terminate_timeout_ms, clock=self._clock)
        except BaseException:
            confirmed = False
        elapsed = (self._clock() - started) * 1000
        self._emit(
            "terminated", slot=slot, generation=generation, pid=getattr(kernel, "pid", None),
            reason=None if confirmed is True else "termination_unconfirmed",
            timings={"terminate": elapsed}, context=context,
        )
        with self._condition:
            if slot.generation != generation:
                return
            if confirmed is not True:
                slot.state = "quarantined"
                slot.last_error = "termination_unconfirmed"
                self._notify()
                return
            slot.kernel = None
            if self._closed:
                slot.state = "unavailable"
                self._notify()
                return
            slot.generation += 1
            slot.state = "starting"
            self._notify()
            self._spawn_start(slot, slot.generation)

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._notify()
            live = []
            for slot in self._slots:
                for kernel in (slot.kernel, slot.pending_kernel):
                    if kernel is not None and all(existing is not kernel for _, existing in live):
                        live.append((slot, kernel))
                slot.pending_kernel = None
        for slot, kernel in live:
            try:
                confirmed = _supervised(lambda k=kernel: k.terminate(timeout_ms=self.terminate_timeout_ms),
                                        self.terminate_timeout_ms, clock=self._clock)
            except BaseException:
                confirmed = False
            with self._condition:
                slot.state = "unavailable" if confirmed else "quarantined"
                if confirmed and slot.kernel is kernel:
                    slot.kernel = None
                self._notify()
