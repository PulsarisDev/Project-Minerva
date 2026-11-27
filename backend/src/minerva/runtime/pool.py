import queue
from collections.abc import Callable
from typing import Protocol


class PoolError(Exception):
    pass


class Kernel(Protocol):
    def evaluate(self, payload: bytes, wall_clock_sec: int, max_output_bytes: int) -> dict:
        ...

    def terminate(self) -> None:
        ...


class KernelPool:
    def __init__(self, factory: Callable[[], Kernel], size: int) -> None:
        if size < 1:
            raise PoolError("pool size must be positive")
        self._factory = factory
        self._available: queue.Queue[Kernel] = queue.Queue()
        for _ in range(size):
            self._available.put(factory())

    def ready_count(self) -> int:
        return self._available.qsize()

    def evaluate(self, payload: bytes, *, wall_clock_sec: int, max_output_bytes: int) -> dict:
        if not isinstance(payload, bytes) or payload.startswith(b"8C"):
            raise PoolError("wxf header must be uncompressed 8:")
        kernel = self._available.get()
        try:
            result = kernel.evaluate(payload, wall_clock_sec, max_output_bytes)
            output = result.get("wxf_base64", result.get("output", ""))
            if len(str(output).encode()) > max_output_bytes:
                raise PoolError("output exceeds 1 MiB")
            return result
        except PoolError:
            raise
        finally:
            kernel.terminate()
            self._available.put(self._factory())
