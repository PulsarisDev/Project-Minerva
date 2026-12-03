"""Boundary cases for queue admission and exclusive lease ownership."""

import asyncio
import time

import pytest

from minerva.compute.models import EngineEnvironment
from minerva.runtime.reuse_pool import PoolFault, ReusableKernelPool


ENV = EngineEnvironment(engine_version="15.0.0", system_id="Linux-x86-64")


class IdleKernel:
    pid = 901
    environment = ENV

    def terminate(self, *, timeout_ms):
        return True


async def ready_pool(**options):
    pool = ReusableKernelPool(IdleKernel, size=1, environment=ENV, **options)
    pool.start()
    deadline = time.monotonic() + 2
    while pool.health()["ready"] != 1 and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    assert pool.health()["ready"] == 1
    return pool


def test_expired_waiter_frees_queue_place_before_new_admission():
    asyncio.run(_expired_waiter_frees_queue_place_before_new_admission())


async def _expired_waiter_frees_queue_place_before_new_admission():
    now = [0.0]
    pool = await ready_pool(max_pending=1, queue_timeout_ms=30_000, clock=lambda: now[0])
    expired = replacement = None
    try:
        holder = await pool.acquire_async(None)
        expired = asyncio.create_task(pool.acquire_async(None))
        await asyncio.sleep(0)
        assert pool.health()["pending"] == 1

        now[0] = 31.0
        replacement = asyncio.create_task(pool.acquire_async(None))
        with pytest.raises(PoolFault) as raised:
            await asyncio.wait_for(expired, timeout=0.5)
        assert raised.value.code == "queue_timeout"
        assert pool.health()["pending"] == 1

        pool.release_unused(holder[0])
        replacement_lease = await asyncio.wait_for(replacement, timeout=1)
        assert pool.health()["busy"] == 1
        pool.release_unused(replacement_lease[0])
    finally:
        for task in (expired, replacement):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, PoolFault):
                    pass
            elif task is not None and not task.cancelled():
                task.exception()
        pool.close()


def test_late_release_of_previous_lease_cannot_free_current_lease():
    asyncio.run(_late_release_of_previous_lease_cannot_free_current_lease())


async def _late_release_of_previous_lease_cannot_free_current_lease():
    pool = await ready_pool()
    next_waiter = None
    try:
        previous = await pool.acquire_async(None)
        pool.release_unused(previous[0])
        current = await pool.acquire_async(None)
        assert pool.health()["busy"] == 1

        pool.release_unused(previous[0])
        next_waiter = asyncio.create_task(pool.acquire_async(None))
        await asyncio.sleep(0)
        assert pool.health()["busy"] == 1
        assert pool.health()["ready"] == 0
        assert pool.health()["pending"] == 1
        assert not next_waiter.done()

        pool.release_unused(current[0])
        next_lease = await asyncio.wait_for(next_waiter, timeout=1)
        pool.release_unused(next_lease[0])
        assert pool.health()["ready"] == 1
    finally:
        if next_waiter is not None and not next_waiter.done():
            next_waiter.cancel()
            try:
                await next_waiter
            except asyncio.CancelledError:
                pass
        pool.close()
