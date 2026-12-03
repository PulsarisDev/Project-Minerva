import asyncio
import threading
import time

import pytest
from wolframclient.serializers import export

from minerva.compute.models import EngineEnvironment
from minerva.runtime.reuse_pool import PoolFault, ReusableKernelPool


ENV = EngineEnvironment(engine_version="15.0.0", system_id="Linux-x86-64")
SCOPE = "Minerva`Task" + "a" * 32 + "`"
PROGRAM = export(2, target_format="wxf")
RESULT = export(3, target_format="wxf")


class FakeKernel:
    next_pid = 100

    def __init__(self):
        self.pid = FakeKernel.next_pid
        FakeKernel.next_pid += 1
        self.environment = ENV
        self.dead = False
        self.cleanup_calls = []
        self.evaluate_calls = []

    def evaluate(self, payload, *, timeout_ms):
        self.evaluate_calls.append((payload, timeout_ms))
        return RESULT

    def cleanup(self, scope, *, timeout_ms):
        self.cleanup_calls.append((scope, timeout_ms))
        return True

    def terminate(self, *, timeout_ms):
        self.dead = True
        return True


def wait_until(predicate, timeout=1):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition not reached")


def test_capacity_one_reuses_same_process_after_verified_cleanup():
    created = []

    def factory():
        kernel = FakeKernel()
        created.append(kernel)
        return kernel

    pool = ReusableKernelPool(factory, size=1, environment=ENV)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    first = pool.evaluate(PROGRAM, wall_time_ms=1000, max_output_bytes=100,
                          scope=SCOPE, validator=lambda raw: {"raw": raw}, cancellation=None)
    second = pool.evaluate(PROGRAM, wall_time_ms=1000, max_output_bytes=100,
                           scope=SCOPE, validator=lambda raw: {"raw": raw}, cancellation=None)
    assert first["parsed"] == {"raw": RESULT}
    assert first["pid"] == second["pid"] == created[0].pid
    assert created[0].cleanup_calls == [(SCOPE, 5000), (SCOPE, 5000)]
    assert not created[0].dead
    pool.close()


@pytest.mark.parametrize("size", [1, 2])
def test_live_kernels_plus_unlanded_starts_never_exceed_capacity(size):
    lock = threading.Lock()
    live = 0
    peak = 0
    release_start = threading.Event()
    entered = threading.Barrier(size)

    class HoldingKernel(FakeKernel):
        def __init__(self):
            nonlocal live, peak
            super().__init__()
            with lock:
                live += 1
                peak = max(peak, live)
            entered.wait(1)
            release_start.wait(1)

        def terminate(self, *, timeout_ms):
            nonlocal live
            with lock:
                live -= 1
            self.dead = True
            return True

    pool = ReusableKernelPool(HoldingKernel, size=size, environment=ENV, startup_timeout_ms=2000)
    pool.start()
    wait_until(lambda: peak == size)
    assert peak == size
    release_start.set()
    wait_until(lambda: pool.health()["ready"] == size)
    assert peak == size
    pool.close()


def test_replacement_does_not_start_until_terminate_returns():
    created = []
    release_term = threading.Event()

    class StuckThenExit(FakeKernel):
        def __init__(self):
            super().__init__()
            created.append(self)

        def evaluate(self, payload, *, timeout_ms):
            raise RuntimeError("crashed")

        def terminate(self, *, timeout_ms):
            release_term.wait(1)
            self.dead = True
            return True

    pool = ReusableKernelPool(StuckThenExit, size=1, environment=ENV,
                              terminate_timeout_ms=2000, retry_interval_ms=0)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    with pytest.raises(PoolFault) as raised:
        pool.evaluate(PROGRAM, wall_time_ms=1000, max_output_bytes=100,
                      scope=SCOPE, validator=lambda raw: raw, cancellation=None)
    assert raised.value.code == "kernel_failed"
    time.sleep(0.05)
    assert len(created) == 1
    assert pool.slots()[0]["state"] == "retiring"
    release_term.set()
    wait_until(lambda: len(created) == 2)
    wait_until(lambda: pool.health()["ready"] == 1)
    assert pool.slots()[0]["generation"] == 2
    pool.close()


def test_math_block_and_failed_check_reuse_one_slot_without_replacement():
    created = []

    def factory():
        kernel = FakeKernel()
        created.append(kernel)
        return kernel

    pool = ReusableKernelPool(factory, size=1, environment=ENV)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    generation = pool.slots()[0]["generation"]
    pool.evaluate(PROGRAM, wall_time_ms=1000, max_output_bytes=100, scope=SCOPE,
                  validator=lambda raw: {"execution": "precondition_blocked"}, cancellation=None)
    pool.evaluate(PROGRAM, wall_time_ms=1000, max_output_bytes=100, scope=SCOPE,
                  validator=lambda raw: {"execution": "succeeded", "checks": [{"status": "failed"}]},
                  cancellation=None)
    assert len(created) == 1
    assert created[0].dead is False
    assert pool.slots() == [{"index": 0, "state": "ready", "generation": generation, "pid": created[0].pid}]
    pool.close()


def test_queue_wait_does_not_reduce_the_execution_budget():
    occupied = threading.Event()
    release = threading.Event()
    budgets = []

    class BlockingKernel(FakeKernel):
        def evaluate(self, payload, *, timeout_ms):
            budgets.append(timeout_ms)
            occupied.set()
            release.wait(1)
            return RESULT

    pool = ReusableKernelPool(BlockingKernel, size=1, environment=ENV, queue_timeout_ms=500)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    first = threading.Thread(target=lambda: pool.evaluate(
        PROGRAM, wall_time_ms=1000, max_output_bytes=100,
        scope=SCOPE, validator=lambda raw: raw, cancellation=None))
    first.start()
    assert occupied.wait(1)
    second = threading.Thread(target=lambda: pool.evaluate(
        PROGRAM, wall_time_ms=1000, max_output_bytes=100,
        scope=SCOPE, validator=lambda raw: raw, cancellation=None))
    second.start()
    wait_until(lambda: pool.health()["pending"] == 1)
    release.set()
    first.join(1)
    second.join(1)
    assert budgets == [1000, 1000]
    pool.close()


class ManualClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, pool: ReusableKernelPool, seconds: float) -> None:
        with pool._condition:
            self.now += seconds
            pool._condition.notify_all()


def test_default_queue_is_twice_capacity():
    pool = ReusableKernelPool(FakeKernel, size=2, environment=ENV)
    assert pool.max_pending == 4


def test_fifo_expiry_cancel_and_acquire_use_the_test_clock():
    clock = ManualClock()
    occupied = threading.Event()
    release = threading.Event()
    order = []
    hold = export(2, target_format="wxf")
    first = export(4, target_format="wxf")
    second = export(5, target_format="wxf")
    third = export(6, target_format="wxf")
    errors = []
    cancel_first = threading.Event()

    class BlockingKernel(FakeKernel):
        def evaluate(self, payload, *, timeout_ms):
            order.append((payload, timeout_ms))
            if payload == hold:
                occupied.set()
                release.wait(1)
            return RESULT

    pool = ReusableKernelPool(BlockingKernel, size=1, environment=ENV,
                              queue_timeout_ms=1000, clock=clock)
    assert pool.max_pending == 2
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)

    def queued(payload, cancellation=None):
        try:
            pool.evaluate(payload, wall_time_ms=5_000, max_output_bytes=100,
                          scope=SCOPE, validator=lambda raw: raw, cancellation=cancellation)
        except PoolFault as exc:
            errors.append((payload, exc.code))

    holder = threading.Thread(target=queued, args=(hold,))
    holder.start()
    assert occupied.wait(1)
    earlier = threading.Thread(target=queued, args=(first, cancel_first))
    earlier.start()
    wait_until(lambda: pool.health()["pending"] == 1)
    later = threading.Thread(target=queued, args=(second,))
    later.start()
    wait_until(lambda: pool.health()["pending"] == 2)
    with pytest.raises(PoolFault) as raised:
        pool.evaluate(third, wall_time_ms=1000, max_output_bytes=100,
                      scope=SCOPE, validator=lambda raw: raw, cancellation=None)
    assert raised.value.code == "queue_full"
    cancel_first.set()
    earlier.join(1)
    assert errors == [(first, "cancelled")]
    assert pool.health()["pending"] == 1
    release.set()
    holder.join(1)
    later.join(1)
    assert order == [(hold, 5000), (second, 5000)]
    clock.advance(pool, 1.0)
    expired = []

    def expire():
        try:
            pool.evaluate(third, wall_time_ms=1000, max_output_bytes=100,
                          scope=SCOPE, validator=lambda raw: raw, cancellation=None)
        except PoolFault as exc:
            expired.append(exc.code)

    # The kernel is free, so this acquires immediately. Expire a waiter behind a new holder.
    occupied.clear()
    release.clear()
    again = threading.Thread(target=queued, args=(hold,))
    again.start()
    assert occupied.wait(1)
    expiring = threading.Thread(target=expire)
    expiring.start()
    wait_until(lambda: pool.health()["pending"] == 1)
    clock.advance(pool, 1.0)
    expiring.join(1)
    assert expired == ["queue_timeout"]
    release.set()
    again.join(1)
    pool.close()


def test_close_fails_waiters_and_terminates_a_kernel_still_starting():
    entered = threading.Event()
    release = threading.Event()
    created = []

    def factory():
        kernel = FakeKernel()
        created.append(kernel)
        entered.set()
        release.wait(2)
        return kernel

    pool = ReusableKernelPool(
        factory, size=1, environment=ENV, startup_timeout_ms=5_000, queue_timeout_ms=5_000,
    )
    pool.start()
    assert entered.wait(1)
    errors = []

    def wait():
        try:
            _run(pool)
        except PoolFault as exc:
            errors.append(exc.code)

    waiter = threading.Thread(target=wait)
    waiter.start()
    wait_until(lambda: pool.health()["pending"] == 1)
    assert pool.health()["status"] == "starting"
    started = time.monotonic()
    pool.close()
    waiter.join(1)
    assert errors == ["pool_unavailable"]
    assert time.monotonic() - started < 1
    assert not waiter.is_alive()
    release.set()
    wait_until(lambda: created[0].dead)


def test_execution_deadline_uses_the_queue_clock():
    clock = ManualClock()
    entered = threading.Event()

    class BlockingKernel(FakeKernel):
        def evaluate(self, payload, *, timeout_ms):
            entered.set()
            time.sleep(2)
            return RESULT

    pool = ReusableKernelPool(BlockingKernel, size=1, environment=ENV, clock=clock)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    errors = []

    def run():
        try:
            pool.evaluate(PROGRAM, wall_time_ms=1000, max_output_bytes=100,
                          scope=SCOPE, validator=lambda raw: raw, cancellation=None)
        except PoolFault as exc:
            errors.append(exc.code)

    worker = threading.Thread(target=run)
    worker.start()
    assert entered.wait(1)
    time.sleep(0.05)
    assert errors == []
    clock.advance(pool, 1.0)
    worker.join(1)
    assert errors == ["execution_timeout"]
    pool.close()


def test_expired_sync_waiter_does_not_receive_a_returned_slot():
    clock = ManualClock()
    occupied = threading.Event()
    release = threading.Event()
    calls = []

    class BlockingKernel(FakeKernel):
        def evaluate(self, payload, *, timeout_ms):
            calls.append(payload)
            occupied.set()
            release.wait(2)
            return RESULT

    pool = ReusableKernelPool(
        BlockingKernel, size=1, environment=ENV, queue_timeout_ms=1000, clock=clock,
    )
    pool.start()
    holder = None
    try:
        wait_until(lambda: pool.health()["ready"] == 1)
        holder = threading.Thread(target=lambda: pool.evaluate(
            PROGRAM, wall_time_ms=5000, max_output_bytes=100,
            scope=SCOPE, validator=lambda raw: raw, cancellation=None,
        ))
        holder.start()
        assert occupied.wait(1)
        errors = []

        def queued():
            try:
                pool.evaluate(export(4, target_format="wxf"), wall_time_ms=5000, max_output_bytes=100,
                              scope=SCOPE, validator=lambda raw: raw, cancellation=None)
            except PoolFault as exc:
                errors.append(exc.code)

        waiter = threading.Thread(target=queued)
        waiter.start()
        wait_until(lambda: pool.health()["pending"] == 1)
        clock.now += 2
        release.set()
        waiter.join(1)
        holder.join(1)
        assert errors == ["queue_timeout"]
        assert calls == [PROGRAM]
        assert pool.health()["ready"] == 1
        assert pool.health()["busy"] == 0
    finally:
        release.set()
        if holder is not None and holder.is_alive():
            holder.join(1)
        pool.close()


def test_expired_async_waiter_does_not_receive_a_returned_slot():
    asyncio.run(_expired_async_waiter_does_not_receive_a_returned_slot())


async def _expired_async_waiter_does_not_receive_a_returned_slot():
    clock = ManualClock()
    occupied = threading.Event()
    release = threading.Event()
    calls = []

    class BlockingKernel(FakeKernel):
        def evaluate(self, payload, *, timeout_ms):
            calls.append(payload)
            occupied.set()
            release.wait(2)
            return RESULT

    pool = ReusableKernelPool(
        BlockingKernel, size=1, environment=ENV, queue_timeout_ms=1000, clock=clock,
    )
    pool.start()
    holder = None
    try:
        wait_until(lambda: pool.health()["ready"] == 1)
        holder = asyncio.create_task(asyncio.to_thread(
            pool.evaluate, PROGRAM, wall_time_ms=5000, max_output_bytes=100,
            scope=SCOPE, validator=lambda raw: raw, cancellation=None,
        ))
        for _ in range(200):
            if occupied.is_set():
                break
            await asyncio.sleep(0.01)
        else:
            raise AssertionError("kernel was not leased")
        waiting = asyncio.create_task(pool.acquire_async(None))
        for _ in range(200):
            if pool.health()["pending"] == 1:
                break
            await asyncio.sleep(0.01)
        else:
            raise AssertionError("async waiter did not queue")
        clock.now += 2
        release.set()
        with pytest.raises(PoolFault) as raised:
            await asyncio.wait_for(waiting, timeout=1)
        assert raised.value.code == "queue_timeout"
        await asyncio.wait_for(holder, timeout=2)
        holder = None
        assert calls == [PROGRAM]
        assert pool.health()["ready"] == 1
        assert pool.health()["busy"] == 0
    finally:
        release.set()
        if holder is not None:
            await asyncio.wait_for(holder, timeout=2)
        pool.close()


def test_async_waiters_do_not_each_occupy_a_thread():
    asyncio.run(_async_waiters_do_not_each_occupy_a_thread())


async def _async_waiters_do_not_each_occupy_a_thread():
    occupied = threading.Event()
    release = threading.Event()

    class BlockingKernel(FakeKernel):
        def evaluate(self, payload, *, timeout_ms):
            occupied.set()
            release.wait(2)
            return RESULT

    pool = ReusableKernelPool(
        BlockingKernel, size=1, environment=ENV, max_pending=2, queue_timeout_ms=2000,
    )
    pool.start()
    try:
        wait_until(lambda: pool.health()["ready"] == 1)
        holder = asyncio.create_task(asyncio.to_thread(
            pool.evaluate, PROGRAM, wall_time_ms=1000, max_output_bytes=100,
            scope=SCOPE, validator=lambda raw: raw, cancellation=None,
        ))
        for _ in range(200):
            if occupied.is_set():
                break
            await asyncio.sleep(0.01)
        else:
            raise AssertionError("kernel was not leased")
        before = threading.active_count()
        waiting = [asyncio.create_task(pool.acquire_async(None)) for _ in range(2)]
        await asyncio.sleep(0.05)
        assert pool.health()["pending"] == 2
        assert threading.active_count() <= before
        with pytest.raises(PoolFault) as raised:
            await pool.acquire_async(None)
        assert raised.value.code == "queue_full"
        waiting[0].cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting[0]
        assert pool.health()["pending"] == 1
        release.set()
        slot, _queue_ms = await asyncio.wait_for(waiting[1], timeout=2)
        pool.release_unused(slot)
        await holder
    finally:
        release.set()
        pool.close()


def test_queue_full_is_distinct_from_queued_waiter_timeout():
    occupied = threading.Event()
    release = threading.Event()

    class BlockingKernel(FakeKernel):
        def evaluate(self, payload, *, timeout_ms):
            occupied.set()
            release.wait(1)
            return RESULT

    pool = ReusableKernelPool(BlockingKernel, size=1, environment=ENV,
                              max_pending=1, queue_timeout_ms=80)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    first = threading.Thread(target=lambda: pool.evaluate(
        PROGRAM, wall_time_ms=1000, max_output_bytes=100,
        scope=SCOPE, validator=lambda raw: raw, cancellation=None))
    first.start()
    assert occupied.wait(1)
    errors = []

    def queued():
        try:
            pool.evaluate(PROGRAM, wall_time_ms=1000, max_output_bytes=100,
                          scope=SCOPE, validator=lambda raw: raw, cancellation=None)
        except PoolFault as exc:
            errors.append(exc.code)

    second = threading.Thread(target=queued)
    second.start()
    wait_until(lambda: pool.health()["pending"] == 1)
    with pytest.raises(PoolFault) as raised:
        pool.evaluate(PROGRAM, wall_time_ms=1000, max_output_bytes=100,
                      scope=SCOPE, validator=lambda raw: raw, cancellation=None)
    assert raised.value.code == "queue_full"
    second.join(1)
    assert errors == ["queue_timeout"]
    release.set()
    first.join(1)
    pool.close()


def test_late_start_keeps_capacity_reserved_until_process_is_terminated():
    release = threading.Event()
    created = []

    def factory():
        release.wait(1)
        kernel = FakeKernel()
        created.append(kernel)
        return kernel

    pool = ReusableKernelPool(factory, size=1, environment=ENV,
                              startup_timeout_ms=20, retry_interval_ms=0)
    pool.start()
    wait_until(lambda: pool.health()["quarantined"] == 1)
    assert created == []
    release.set()
    wait_until(lambda: len(created) == 1)
    wait_until(lambda: created[0].dead)
    wait_until(lambda: pool.health()["unavailable_slots"] == 1)
    assert pool.health()["ready"] == 0
    assert pool.health()["quarantined"] == 0
    assert len(created) == 1
    pool.close()


def test_cleanup_failure_preserves_captured_result_and_replaces_after_exit():
    created = []

    class CleanupFails(FakeKernel):
        def cleanup(self, scope, *, timeout_ms):
            self.cleanup_calls.append((scope, timeout_ms))
            return False

    def factory():
        kernel = CleanupFails() if not created else FakeKernel()
        created.append(kernel)
        return kernel

    pool = ReusableKernelPool(factory, size=1, environment=ENV, retry_interval_ms=0)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    captured = pool.evaluate(PROGRAM, wall_time_ms=1000, max_output_bytes=100,
                             scope=SCOPE, validator=lambda raw: raw, cancellation=None)
    assert captured["parsed"] == RESULT
    wait_until(lambda: created[0].dead)
    wait_until(lambda: pool.health()["ready"] == 1)
    assert len(created) == 2
    assert pool.health()["last_error"] == "cleanup_failed"
    pool.close()


def test_next_request_waits_until_cleanup_is_confirmed():
    release_cleanup = threading.Event()
    calls = []

    class GatedCleanup(FakeKernel):
        def evaluate(self, payload, *, timeout_ms):
            calls.append(payload)
            return RESULT

        def cleanup(self, scope, *, timeout_ms):
            release_cleanup.wait(1)
            return True

    pool = ReusableKernelPool(GatedCleanup, size=1, environment=ENV, cleanup_timeout_ms=2000)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    first = threading.Thread(target=lambda: pool.evaluate(
        PROGRAM, wall_time_ms=1000, max_output_bytes=100,
        scope=SCOPE, validator=lambda raw: raw, cancellation=None))
    first.start()
    wait_until(lambda: pool.health()["cleaning"] == 1)
    second = threading.Thread(target=lambda: pool.evaluate(
        PROGRAM, wall_time_ms=1000, max_output_bytes=100,
        scope=SCOPE, validator=lambda raw: raw, cancellation=None))
    second.start()
    time.sleep(0.05)
    assert calls == [PROGRAM]
    release_cleanup.set()
    first.join(1)
    second.join(1)
    assert calls == [PROGRAM, PROGRAM]
    pool.close()


def test_hung_evaluation_returns_before_replacement_and_keeps_the_slot():
    class Hung(FakeKernel):
        def evaluate(self, payload, *, timeout_ms):
            time.sleep(5)
            return RESULT

        def terminate(self, *, timeout_ms):
            time.sleep(5)
            return False

    pool = ReusableKernelPool(Hung, size=1, environment=ENV)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    started = time.monotonic()
    with pytest.raises(PoolFault) as raised:
        pool.evaluate(PROGRAM, wall_time_ms=40, max_output_bytes=100,
                      scope=SCOPE, validator=lambda raw: raw, cancellation=None)
    assert raised.value.code == "execution_timeout"
    assert time.monotonic() - started < 1
    assert pool.slots()[0]["state"] in {"retiring", "quarantined"}
    assert pool.health()["ready"] == 0
    pool.close()


def test_hung_cleanup_returns_the_result_without_waiting_for_a_new_kernel():
    class SlowCleanup(FakeKernel):
        def cleanup(self, scope, *, timeout_ms):
            time.sleep(5)
            return True

    created = []

    def factory():
        kernel = SlowCleanup()
        created.append(kernel)
        return kernel

    pool = ReusableKernelPool(factory, size=1, environment=ENV, cleanup_timeout_ms=40)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    started = time.monotonic()
    captured = pool.evaluate(PROGRAM, wall_time_ms=1000, max_output_bytes=100,
                             scope=SCOPE, validator=lambda raw: raw, cancellation=None)
    assert captured["parsed"] == RESULT
    assert time.monotonic() - started < 1
    assert len(created) == 1
    assert pool.health()["ready"] == 0
    pool.close()


def test_unconfirmed_termination_retains_capacity_and_reports_unavailable():
    calls = []

    class BadKernel(FakeKernel):
        def evaluate(self, payload, *, timeout_ms):
            raise RuntimeError("crashed")

        def terminate(self, *, timeout_ms):
            return False

    def factory():
        calls.append(1)
        return BadKernel()

    pool = ReusableKernelPool(factory, size=1, environment=ENV)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    with pytest.raises(PoolFault) as raised:
        pool.evaluate(PROGRAM, wall_time_ms=1000, max_output_bytes=100,
                      scope=SCOPE, validator=lambda raw: raw, cancellation=None)
    assert raised.value.code == "kernel_failed"
    wait_until(lambda: pool.health()["quarantined"] == 1)
    with pytest.raises(PoolFault) as unavailable:
        pool.evaluate(PROGRAM, wall_time_ms=1000, max_output_bytes=100,
                      scope=SCOPE, validator=lambda raw: raw, cancellation=None)
    assert unavailable.value.code == "pool_unavailable"
    assert len(calls) == 1
    pool.close()


def test_validator_failure_is_protocol_error_and_never_reuses_kernel():
    created = []

    def factory():
        kernel = FakeKernel()
        created.append(kernel)
        return kernel

    pool = ReusableKernelPool(factory, size=1, environment=ENV, retry_interval_ms=0)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    with pytest.raises(PoolFault) as raised:
        pool.evaluate(PROGRAM, wall_time_ms=1000, max_output_bytes=100,
                      scope=SCOPE, validator=lambda raw: (_ for _ in ()).throw(ValueError("bad envelope")),
                      cancellation=None)
    assert raised.value.code == "protocol_error"
    wait_until(lambda: created[0].dead)
    pool.close()


def test_cancelled_middle_waiter_is_removed_without_running():
    occupied = threading.Event()
    release = threading.Event()
    calls = []

    class BlockingKernel(FakeKernel):
        def evaluate(self, payload, *, timeout_ms):
            calls.append(payload)
            occupied.set()
            if len(calls) == 1:
                release.wait(1)
            return RESULT

    pool = ReusableKernelPool(BlockingKernel, size=1, environment=ENV, queue_timeout_ms=500)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    first = threading.Thread(target=lambda: pool.evaluate(
        PROGRAM, wall_time_ms=1000, max_output_bytes=100,
        scope=SCOPE, validator=lambda raw: raw, cancellation=None))
    first.start()
    assert occupied.wait(1)
    cancellation = threading.Event()
    outcome = []

    def queued():
        try:
            pool.evaluate(PROGRAM, wall_time_ms=1000, max_output_bytes=100,
                          scope=SCOPE, validator=lambda raw: raw, cancellation=cancellation)
        except PoolFault as exc:
            outcome.append(exc.code)

    middle = threading.Thread(target=queued)
    middle.start()
    wait_until(lambda: pool.health()["pending"] == 1)
    cancellation.set()
    middle.join(1)
    assert outcome == ["cancelled"]
    assert pool.health()["pending"] == 0
    release.set()
    first.join(1)
    assert len(calls) == 1
    pool.close()


def test_result_acquired_before_cancellation_still_cleans_and_reuses():
    cancellation = threading.Event()
    created = []

    class LateCancel(FakeKernel):
        def cleanup(self, scope, *, timeout_ms):
            cancellation.set()
            time.sleep(0.03)
            return super().cleanup(scope, timeout_ms=timeout_ms)

    def factory():
        kernel = LateCancel()
        created.append(kernel)
        return kernel

    pool = ReusableKernelPool(factory, size=1, environment=ENV)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    result = pool.evaluate(PROGRAM, wall_time_ms=1000, max_output_bytes=100,
                           scope=SCOPE, validator=lambda raw: {"valid": True},
                           cancellation=cancellation)
    assert result["parsed"] == {"valid": True}
    assert cancellation.is_set()
    assert pool.health()["ready"] == 1
    assert not created[0].dead
    assert len(created) == 1
    again = pool.evaluate(PROGRAM, wall_time_ms=1000, max_output_bytes=100,
                          scope=SCOPE, validator=lambda raw: raw, cancellation=None)
    assert again["pid"] == result["pid"]
    pool.close()


def test_cancellation_before_result_retires_the_kernel_once():
    entered = threading.Event()
    release = threading.Event()
    created = []

    class Blocking(FakeKernel):
        def evaluate(self, payload, *, timeout_ms):
            entered.set()
            release.wait(2)
            return RESULT

    def factory():
        kernel = Blocking()
        created.append(kernel)
        return kernel

    pool = ReusableKernelPool(factory, size=1, environment=ENV, terminate_timeout_ms=200)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    cancellation = threading.Event()
    outcome = []

    def run():
        try:
            pool.evaluate(PROGRAM, wall_time_ms=1000, max_output_bytes=100,
                          scope=SCOPE, validator=lambda raw: raw, cancellation=cancellation)
        except PoolFault as exc:
            outcome.append(exc.code)

    worker = threading.Thread(target=run)
    worker.start()
    assert entered.wait(1)
    cancellation.set()
    worker.join(1)
    assert outcome == ["cancelled"]
    assert not worker.is_alive()
    release.set()
    wait_until(lambda: pool.health()["ready"] == 1)
    assert created[0].dead
    assert len(created) == 2
    assert pool.slots()[0]["generation"] == 2
    assert pool.slots()[0]["pid"] == created[1].pid
    pool.close()


def test_overlapping_failure_signals_replenish_one_kernel():
    entered = threading.Event()
    created = []
    terminations = []

    class Racing(FakeKernel):
        def evaluate(self, payload, *, timeout_ms):
            entered.set()
            time.sleep(0.05)
            raise RuntimeError("kernel exited")

        def terminate(self, *, timeout_ms):
            terminations.append(self.pid)
            return super().terminate(timeout_ms=timeout_ms)

    def factory():
        kernel = Racing()
        created.append(kernel)
        return kernel

    pool = ReusableKernelPool(factory, size=1, environment=ENV, terminate_timeout_ms=200)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    cancellation = threading.Event()
    outcome = []

    def run():
        try:
            pool.evaluate(PROGRAM, wall_time_ms=30, max_output_bytes=100,
                          scope=SCOPE, validator=lambda raw: raw, cancellation=cancellation)
        except PoolFault as exc:
            outcome.append(exc.code)

    worker = threading.Thread(target=run)
    worker.start()
    assert entered.wait(1)
    cancellation.set()
    worker.join(1)
    assert outcome in (["cancelled"], ["execution_timeout"], ["kernel_failed"])
    assert not worker.is_alive()
    wait_until(lambda: pool.health()["ready"] == 1)
    assert terminations == [created[0].pid]
    assert len(created) == 2
    assert pool.slots()[0]["generation"] == 2
    assert pool.slots()[0]["pid"] == created[1].pid
    pool.close()


def test_recovery_defaults_match_the_finite_replenishment_cycle():
    pool = ReusableKernelPool(FakeKernel, size=1, environment=ENV)
    assert pool.max_start_attempts == 3
    assert pool.startup_timeout_ms == 180_000
    assert pool.retry_interval_ms == 2_000


def test_exhausted_replenishment_stops_and_reports_unavailable():
    stamps = []

    class Dying(FakeKernel):
        def evaluate(self, payload, *, timeout_ms):
            raise RuntimeError("kernel exited")

    def factory():
        stamps.append(time.monotonic())
        if len(stamps) == 1:
            return Dying()
        raise _StartFailure(FakeKernel(), exit_confirmed=True)

    pool = ReusableKernelPool(
        factory, size=1, environment=ENV, max_start_attempts=3,
        retry_interval_ms=50, terminate_timeout_ms=50, startup_timeout_ms=1000,
    )
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    with pytest.raises(PoolFault) as failed:
        pool.evaluate(PROGRAM, wall_time_ms=1000, max_output_bytes=100,
                      scope=SCOPE, validator=lambda raw: raw, cancellation=None)
    assert failed.value.code == "kernel_failed"
    wait_until(lambda: pool.health()["unavailable_slots"] == 1)
    assert len(stamps) == 4
    assert stamps[2] - stamps[1] >= 0.045
    assert stamps[3] - stamps[2] >= 0.045
    time.sleep(0.12)
    assert len(stamps) == 4
    assert pool.slots()[0]["state"] == "unavailable"
    assert pool.health()["status"] == "unavailable"
    assert pool.health()["last_error"] == "start failed"
    with pytest.raises(PoolFault) as unavailable:
        pool.evaluate(PROGRAM, wall_time_ms=1000, max_output_bytes=100,
                      scope=SCOPE, validator=lambda raw: raw, cancellation=None)
    assert unavailable.value.code == "pool_unavailable"
    pool.close()


def test_two_ready_slots_run_on_distinct_processes_at_the_same_time():
    entered = threading.Barrier(2, timeout=1)
    release = threading.Event()
    live = set()
    peak = [0]
    lock = threading.Lock()

    class ConcurrentKernel(FakeKernel):
        def evaluate(self, payload, *, timeout_ms):
            with lock:
                live.add(self.pid)
                peak[0] = max(peak[0], len(live))
            entered.wait()
            release.wait(1)
            with lock:
                live.remove(self.pid)
            return RESULT

    pool = ReusableKernelPool(ConcurrentKernel, size=2, environment=ENV)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 2)
    pids = []

    def run():
        result = pool.evaluate(PROGRAM, wall_time_ms=1000, max_output_bytes=100,
                               scope=SCOPE, validator=lambda raw: raw, cancellation=None)
        pids.append(result["pid"])

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    wait_until(lambda: pool.health()["busy"] == 2)
    release.set()
    for thread in threads:
        thread.join(1)
    assert peak[0] == 2
    assert len(set(pids)) == 2
    pool.close()


class _StartFailure(Exception):
    def __init__(self, kernel, *, exit_confirmed):
        super().__init__("start failed")
        self.kernel = kernel
        self.exit_confirmed = exit_confirmed


def test_failed_start_does_not_launch_another_kernel_before_exit_is_confirmed():
    live = 0
    peak = 0
    calls = 0

    def factory():
        nonlocal live, peak, calls
        calls += 1
        live += 1
        peak = max(peak, live)
        if calls == 1:
            kernel = FakeKernel()

            def terminate(*, timeout_ms):
                nonlocal live
                live -= 1
                kernel.dead = True
                return True

            kernel.terminate = terminate
            raise _StartFailure(kernel, exit_confirmed=False)
        return FakeKernel()

    pool = ReusableKernelPool(factory, size=1, environment=ENV,
                              max_start_attempts=3, retry_interval_ms=0, terminate_timeout_ms=50)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    assert calls == 2
    assert peak == 1
    assert live == 1
    pool.close()


def test_unconfirmed_failed_start_keeps_the_only_slot_and_does_not_retry():
    calls = []

    def factory():
        kernel = FakeKernel()
        kernel.terminate = lambda *, timeout_ms: False
        calls.append(kernel)
        raise _StartFailure(kernel, exit_confirmed=False)

    pool = ReusableKernelPool(factory, size=1, environment=ENV,
                              max_start_attempts=3, retry_interval_ms=0, terminate_timeout_ms=20)
    pool.start()
    wait_until(lambda: pool.health()["quarantined"] == 1)
    time.sleep(0.05)
    assert len(calls) == 1
    assert calls[0].dead is False
    assert pool.health()["ready"] == 0
    assert pool.health()["status"] == "unavailable"
    pool.close()


def test_invalid_kernel_environment_terminates_and_leaves_starting():
    created = []

    def factory():
        kernel = FakeKernel()
        kernel.environment = "not-an-environment"
        created.append(kernel)
        return kernel

    pool = ReusableKernelPool(factory, size=1, environment=ENV,
                              max_start_attempts=2, retry_interval_ms=0, terminate_timeout_ms=50)
    pool.start()
    wait_until(lambda: pool.health()["replenishing"] == 0)
    assert pool.health()["status"] == "unavailable"
    assert len(created) == 2
    assert all(kernel.dead for kernel in created)
    pool.close()


HEALTH_FIELDS = {
    "status", "capacity", "ready", "busy", "cleaning", "replenishing",
    "quarantined", "unavailable_slots", "pending", "last_error",
}


def _run(pool, cancellation=None):
    return pool.evaluate(PROGRAM, wall_time_ms=1000, max_output_bytes=100,
                         scope=SCOPE, validator=lambda raw: raw, cancellation=cancellation)


def test_startup_with_zero_ready_queues_until_a_kernel_is_ready():
    release = threading.Event()

    def factory():
        release.wait(1)
        return FakeKernel()

    pool = ReusableKernelPool(factory, size=1, environment=ENV, startup_timeout_ms=2000)
    pool.start()
    try:
        wait_until(lambda: pool.health()["status"] == "starting")
        health = pool.health()
        assert set(health) == HEALTH_FIELDS
        assert health["ready"] == 0
        assert health["replenishing"] == 1
        assert health["pending"] == 0
        assert health["status"] != "unavailable"
        outcome = []
        worker = threading.Thread(target=lambda: outcome.append(_run(pool)))
        worker.start()
        wait_until(lambda: pool.health()["pending"] == 1)
        assert pool.health()["ready"] == 0
        assert pool.health()["status"] == "starting"
        release.set()
        worker.join(1)
        assert outcome[0]["wxf"] == RESULT
        assert pool.health()["status"] == "available"
        assert pool.health()["ready"] == 1
    finally:
        release.set()
        pool.close()


def test_busy_pool_with_zero_ready_queues_instead_of_reporting_unavailable():
    entered = threading.Event()
    release = threading.Event()

    class Blocking(FakeKernel):
        def evaluate(self, payload, *, timeout_ms):
            entered.set()
            release.wait(1)
            return RESULT

    pool = ReusableKernelPool(Blocking, size=1, environment=ENV)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    first = threading.Thread(target=lambda: _run(pool))
    first.start()
    assert entered.wait(1)
    assert pool.health()["ready"] == 0
    assert pool.health()["busy"] == 1
    assert pool.health()["status"] == "available"
    second_result = []
    second = threading.Thread(target=lambda: second_result.append(_run(pool)))
    second.start()
    wait_until(lambda: pool.health()["pending"] == 1)
    assert pool.health()["ready"] == 0
    assert pool.health()["status"] == "available"
    release.set()
    first.join(1)
    second.join(1)
    assert second_result[0]["pid"] == pool.slots()[0]["pid"]
    assert pool.health()["pending"] == 0
    pool.close()


def test_cleanup_with_zero_ready_stays_available_and_queues():
    entered = threading.Event()
    release = threading.Event()

    class SlowCleanup(FakeKernel):
        def cleanup(self, scope, *, timeout_ms):
            entered.set()
            release.wait(1)
            return True

    pool = ReusableKernelPool(SlowCleanup, size=1, environment=ENV, cleanup_timeout_ms=2000)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    first = threading.Thread(target=lambda: _run(pool))
    first.start()
    assert entered.wait(1)
    health = pool.health()
    assert health["ready"] == 0
    assert health["cleaning"] == 1
    assert health["status"] == "available"
    second = threading.Thread(target=lambda: _run(pool))
    second.start()
    wait_until(lambda: pool.health()["pending"] == 1)
    assert pool.health()["status"] == "available"
    release.set()
    first.join(1)
    second.join(1)
    assert pool.health()["ready"] == 1
    assert pool.health()["pending"] == 0
    pool.close()


def test_exhausted_slots_fail_waiters_and_new_requests():
    entered = threading.Event()
    die = threading.Event()
    created = []

    class Hold(FakeKernel):
        def evaluate(self, payload, *, timeout_ms):
            entered.set()
            die.wait(1)
            raise RuntimeError("kernel exited")

    def factory():
        if created:
            raise _StartFailure(FakeKernel(), exit_confirmed=True)
        kernel = Hold()
        created.append(kernel)
        return kernel

    pool = ReusableKernelPool(
        factory, size=1, environment=ENV, max_start_attempts=2,
        retry_interval_ms=0, terminate_timeout_ms=50, queue_timeout_ms=2000,
    )
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    holder = []
    waiter = []

    def hold():
        try:
            _run(pool)
        except PoolFault as exc:
            holder.append(exc.code)

    def wait():
        try:
            _run(pool)
        except PoolFault as exc:
            waiter.append(exc.code)

    threading.Thread(target=hold).start()
    assert entered.wait(1)
    threading.Thread(target=wait).start()
    wait_until(lambda: pool.health()["pending"] == 1)
    assert pool.health()["ready"] == 0
    assert pool.health()["busy"] == 1
    assert pool.health()["status"] == "available"
    die.set()
    wait_until(lambda: holder == ["kernel_failed"] and waiter == ["pool_unavailable"])
    with pytest.raises(PoolFault) as fresh:
        _run(pool)
    assert fresh.value.code == "pool_unavailable"
    health = pool.health()
    assert health["status"] == "unavailable"
    assert health["unavailable_slots"] == 1
    assert health["ready"] == 0
    assert health["pending"] == 0
    assert health["last_error"] == "start failed"
    counted = (health["ready"] + health["busy"] + health["cleaning"] + health["replenishing"]
               + health["quarantined"] + health["unavailable_slots"])
    assert counted == health["capacity"]
    pool.close()


def test_one_exhausted_slot_leaves_the_other_slot_serving():
    created = []
    gate = threading.Lock()

    class Selective(FakeKernel):
        def __init__(self):
            super().__init__()
            self.fail = False

        def evaluate(self, payload, *, timeout_ms):
            if self.fail:
                raise RuntimeError("kernel exited")
            return RESULT

    def factory():
        with gate:
            if len(created) >= 2:
                raise _StartFailure(FakeKernel(), exit_confirmed=True)
            kernel = Selective()
            created.append(kernel)
            return kernel

    pool = ReusableKernelPool(
        factory, size=2, environment=ENV, max_start_attempts=2,
        retry_interval_ms=0, terminate_timeout_ms=50,
    )
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 2)
    victim = next(kernel for kernel in created if kernel.pid == pool.slots()[0]["pid"])
    survivor = next(kernel for kernel in created if kernel.pid != victim.pid)
    victim.fail = True
    with pytest.raises(PoolFault) as failed:
        _run(pool)
    assert failed.value.code == "kernel_failed"
    served = _run(pool)
    assert served["pid"] == survivor.pid
    wait_until(lambda: pool.health()["unavailable_slots"] == 1)
    health = pool.health()
    assert health["status"] == "degraded"
    assert health["ready"] == 1
    assert health["busy"] == 0
    assert health["unavailable_slots"] == 1
    counted = (health["ready"] + health["busy"] + health["cleaning"] + health["replenishing"]
               + health["quarantined"] + health["unavailable_slots"])
    assert counted == health["capacity"] == 2
    assert _run(pool)["pid"] == survivor.pid
    pool.close()


def test_reused_pid_reports_measured_stages_without_invented_zeros():
    pool = ReusableKernelPool(FakeKernel, size=1, environment=ENV)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    first = _run(pool)
    second = _run(pool)
    assert first["pid"] == second["pid"]
    assert first["reused"] is False
    assert second["reused"] is True
    for name in ("decode", "serialize", "terminate"):
        assert first["timings_ms"][name] is None
        assert second["timings_ms"][name] is None
    assert second["timings_ms"]["cold_start"] is None
    assert isinstance(first["timings_ms"]["cold_start"], float)
    assert isinstance(first["timings_ms"]["evaluate"], float)
    assert isinstance(first["timings_ms"]["parse"], float)
    assert isinstance(first["timings_ms"]["cleanup"], float)
    assert first["timings_ms"]["total"] == (
        first["timings_ms"]["queue"] + first["timings_ms"]["evaluate"]
        + first["timings_ms"]["parse"] + first["timings_ms"]["cleanup"]
    )
    completed = [event for event in pool.diagnostics() if event["event"] == "completed"]
    assert [event["reused"] for event in completed] == [False, True]
    assert completed[1]["pid"] == first["pid"]
    pool.close()


def test_cleanup_failure_stays_in_diagnostics_and_logs_no_payload(caplog):
    import logging
    caplog.set_level(logging.INFO, logger="minerva.runtime.pool")
    marker = b"MATHEMATICAL-PAYLOAD"
    secret = "mathpass-SECRET"

    class CleanupFails(FakeKernel):
        def evaluate(self, payload, *, timeout_ms):
            return marker

        def cleanup(self, scope, *, timeout_ms):
            return False

    pool = ReusableKernelPool(CleanupFails, size=1, environment=ENV, retry_interval_ms=0)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    captured = pool.evaluate(
        PROGRAM, wall_time_ms=1000, max_output_bytes=100, scope=SCOPE,
        validator=lambda raw: raw, cancellation=None,
        diagnostic={"request_id": "req-1", "attempt_id": "attempt-1",
                    "manifest_hash": "a" * 64, "license": secret, "program": marker},
    )
    assert captured["wxf"] == marker
    assert "error" not in captured
    assert captured["timings_ms"]["terminate"] is None
    assert secret not in str(captured["timings_ms"])
    faults = [event for event in pool.diagnostics() if event["event"] == "fault"]
    assert faults[-1]["reason"] == "cleanup_failed"
    assert faults[-1]["request_id"] == "req-1"
    assert faults[-1]["attempt_id"] == "attempt-1"
    rendered = str(pool.diagnostics()) + caplog.text
    assert marker.decode() not in rendered
    assert secret not in rendered
    assert len(faults[-1]["reason"]) <= 500
    pool.close()


def test_kernel_failure_log_keeps_the_code_and_drops_the_exception_text(caplog):
    import logging
    caplog.set_level(logging.INFO, logger="minerva.runtime.pool")
    leaked = "MATHEMATICAL-PAYLOAD-" + ("x" * 2000)

    class Boom(FakeKernel):
        def evaluate(self, payload, *, timeout_ms):
            raise RuntimeError(leaked)

    pool = ReusableKernelPool(Boom, size=1, environment=ENV, retry_interval_ms=0,
                              terminate_timeout_ms=50)
    pool.start()
    wait_until(lambda: pool.health()["ready"] == 1)
    with pytest.raises(PoolFault) as raised:
        _run(pool)
    assert raised.value.code == "kernel_failed"
    assert leaked[:500] in str(raised.value)
    rendered = str(pool.diagnostics()) + caplog.text
    assert "MATHEMATICAL-PAYLOAD" not in rendered
    assert any(event["event"] == "fault" and event["reason"] == "kernel_failed"
               for event in pool.diagnostics())
    pool.close()


def test_diagnostic_log_is_bounded_to_recent_events():
    pool = ReusableKernelPool(FakeKernel, size=1, environment=ENV)
    for index in range(120):
        pool._emit("fault", slot=pool._slots[0], generation=index, pid=index,
                   reason="r" * 800, context={"request_id": "q" * 300, "license": "mathpass-SECRET"})
    events = pool.diagnostics()
    assert len(events) == 100
    assert events[0]["generation"] == 20
    assert all(len(event["reason"]) <= 500 for event in events)
    assert all(len(event["request_id"]) <= 128 for event in events)
    assert "license" not in events[-1]
    assert "mathpass-SECRET" not in str(events)
