"""One Wolfram Engine child process with fixed held evaluation and cleanup."""

from __future__ import annotations

import re
import subprocess
import time

from wolframclient.evaluation.kernel.kernelcontroller import WolframKernelController
from wolframclient.language import wlexpr
from wolframclient.language.expression import WLSymbol

from minerva.compute.models import EngineEnvironment
from minerva.ir.unparser import system


def evaluation_expression(payload: bytes, *, wall_time_ms: int):
    if not isinstance(payload, bytes) or not payload.startswith(b"8:") or payload.startswith(b"8C"):
        raise ValueError("uncompressed WXF required")
    if isinstance(wall_time_ms, bool) or not isinstance(wall_time_ms, int) or wall_time_ms <= 0:
        raise ValueError("wall_time_ms must be positive")
    result = WLSymbol("minervaResult")
    captured = WLSymbol("minervaCaptured")
    failed = WLSymbol("$Failed")
    decoded = system("BinaryDeserialize")(payload, system("HoldComplete"))
    limited = system("TimeConstrained")(
        system("ReleaseHold")(decoded), wall_time_ms / 1000, failed,
    )
    serialized = system("With")(
        system("List")(system("Set")(captured, result)),
        system("BinarySerialize")(
            system("HoldComplete")(captured),
            system("Rule")(system("PerformanceGoal"), "Speed"),
        ),
    )
    return system("Module")(
        system("List")(result),
        system("CompoundExpression")(
            system("Set")(result, limited),
            system("If")(system("SameQ")(result, failed), "timeout", serialized),
        ),
    )


def cleanup_expression(scope: str):
    if re.fullmatch(r"Minerva`Task[0-9a-f]{32}`", scope) is None:
        raise ValueError("invalid task scope")
    patterns = [scope + "*", *(scope + bucket + "`*" for bucket in ("S", "P", "Q", "G"))]
    found = WLSymbol("minervaFound")
    remaining = WLSymbol("minervaRemaining")

    def listed():
        return system("Join")(*(system("Names")(pattern) for pattern in patterns))

    # Remove["pattern"] warns when nothing matches. Call it only with symbols Names found.
    return system("Module")(
        system("List")(found, remaining),
        system("CompoundExpression")(
            system("Set")(found, listed()),
            system("If")(
                system("Not")(system("SameQ")(found, system("List")())),
                system("Apply")(system("Remove"), found),
            ),
            system("Set")(remaining, listed()),
            system("SameQ")(remaining, system("List")()),
        ),
    )


# These four caches keep every unique task expression. Table-length caps do not
# stop that growth; leaving the caches off does. This is a startup setting, not a
# per-task ClearSystemCache.
GROWING_CACHE_CATEGORIES = ("Derivative", "Numeric", "Simplify", "Symbolic")


def growing_cache_bound_code() -> str:
    assignments = ", ".join(
        f'"{name}" -> {{"Cache" -> False}}' for name in GROWING_CACHE_CATEGORIES
    )
    patterns = ", ".join(
        '"\\"' + name + '\\" -> {\\"Cache\\" -> False"' for name in GROWING_CACHE_CATEGORIES
    )
    return (
        f'SetSystemOptions["CacheOptions" -> {{{assignments}}}];'
        "And @@ StringContainsQ["
        'ToString[SystemOptions["CacheOptions"], InputForm], '
        f"{{{patterns}}}]"
    )


def disable_growing_caches(session) -> None:
    if session.evaluate(wlexpr(growing_cache_bound_code())) is not True:
        raise RuntimeError("expression caches were not disabled")


class KernelStartError(RuntimeError):
    def __init__(self, message: str = "", *, kernel: object = None, exit_confirmed: bool = False,
                 controller_stopped: bool = True) -> None:
        super().__init__(message or "kernel start failed")
        self.kernel = kernel
        self.exit_confirmed = exit_confirmed
        self.controller_stopped = controller_stopped


def confirm_process_exit(process, *, timeout_ms: int) -> bool:
    if process is None:
        return True
    if process.poll() is not None:
        return True
    try:
        process.terminate()
    except Exception:
        pass
    try:
        process.wait(timeout=timeout_ms / 1000)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
        except Exception:
            pass
        try:
            process.wait(timeout=timeout_ms / 1000)
        except subprocess.TimeoutExpired:
            return process.poll() is not None
    return process.poll() is not None


class ExitConfirmingKernelController(WolframKernelController):
    """Kill a kernel, then wait until the process is gone before dropping its handle."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.exit_confirmed = True
        self.unconfirmed_process = None

    def _kernel_stop(self, gracefully=True):
        process = getattr(self, "kernel_proc", None)
        timeout_ms = max(1, int(float(self.get_parameter("TERMINATE_TIMEOUT")) * 1000))
        try:
            super()._kernel_stop(gracefully=gracefully)
        finally:
            self.exit_confirmed = confirm_process_exit(process, timeout_ms=timeout_ms)
            if not self.exit_confirmed:
                self.unconfirmed_process = process


class WolframKernel:
    def __init__(self, *, startup_timeout_ms: int = 180_000, terminate_timeout_ms: int = 5_000) -> None:
        from wolframclient.evaluation import WolframLanguageSession

        if isinstance(startup_timeout_ms, bool) or not isinstance(startup_timeout_ms, int) or startup_timeout_ms <= 0:
            raise ValueError("startup_timeout_ms must be positive")
        if isinstance(terminate_timeout_ms, bool) or not isinstance(terminate_timeout_ms, int) or terminate_timeout_ms <= 0:
            raise ValueError("terminate_timeout_ms must be positive")
        self._terminate_timeout_ms = terminate_timeout_ms
        self.session = None
        self.process = None
        try:
            self.session = WolframLanguageSession(
                STARTUP_TIMEOUT=startup_timeout_ms / 1000,
                TERMINATE_TIMEOUT=terminate_timeout_ms / 1000,
                controller_class=ExitConfirmingKernelController,
            )
            self.session.start()
            disable_growing_caches(self.session)
            self.environment = EngineEnvironment(
                engine_version=str(self.session.evaluate(WLSymbol("$Version"))),
                system_id=str(self.session.evaluate(WLSymbol("$SystemID"))),
            )
            self.process = self._process_handle()
            if self.process is None or self.process.poll() is not None:
                raise RuntimeError("kernel process handle is unavailable")
            self.pid = self.process.pid
        except BaseException as exc:
            self._raise_after_reap(exc)

    def _process_handle(self):
        controller = getattr(self.session, "kernel_controller", None)
        for name in ("kernel_proc", "kernel_process", "unconfirmed_process"):
            process = getattr(controller, name, None)
            if process is not None:
                return process
        return None

    def _raise_after_reap(self, exc: BaseException) -> None:
        if isinstance(exc, KernelStartError):
            raise exc
        process = self._process_handle()
        if process is not None:
            self.process = process
        confirmed = True
        if self.process is not None and self.process.poll() is None:
            confirmed = confirm_process_exit(self.process, timeout_ms=self._terminate_timeout_ms)
        elif self.process is None:
            confirmed = getattr(getattr(self.session, "kernel_controller", None), "exit_confirmed", True)
        thread_stopped = self._stop_controller(time.monotonic() + self._terminate_timeout_ms / 1000)
        if confirmed is not True or thread_stopped is not True:
            raise KernelStartError(
                str(exc), kernel=self, exit_confirmed=confirmed is True, controller_stopped=thread_stopped,
            ) from exc
        raise exc

    def evaluate(self, payload: bytes, *, timeout_ms: int) -> bytes:
        raw = self.session.evaluate(evaluation_expression(payload, wall_time_ms=timeout_ms))
        if raw == "timeout":
            raise TimeoutError("kernel execution exceeded wall deadline")
        if not isinstance(raw, (bytes, bytearray)):
            raise RuntimeError("kernel returned non-byte transport")
        return bytes(raw)

    def cleanup(self, scope: str, *, timeout_ms: int) -> bool:
        # The pool also supervises this call with its own monotonic deadline.
        del timeout_ms
        return self.session.evaluate(cleanup_expression(scope)) is True

    def terminate(self, *, timeout_ms: int) -> bool:
        deadline = time.monotonic() + timeout_ms / 1000
        process_done = self._reap_process(deadline)
        thread_done = self._stop_controller(deadline)
        return process_done and thread_done

    def _reap_process(self, deadline: float) -> bool:
        if self.process is None:
            return True
        if self.process.poll() is not None:
            return True
        # SIGTERM and SIGKILL share the time left. Waiting the whole budget for SIGTERM
        # lets the caller's supervisor abandon the call before kill() runs.
        self.process.terminate()
        grace = max(0.001, (deadline - time.monotonic()) * 0.4)
        try:
            self.process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            try:
                self.process.kill()
            except Exception:
                pass
            try:
                self.process.wait(timeout=max(0.001, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                return self.process.poll() is not None
        return self.process.poll() is not None

    def _stop_controller(self, deadline: float) -> bool:
        # Killing the kernel process does not end wolframclient's controller thread.
        # That thread is non-daemon and blocks interpreter shutdown.
        session = getattr(self, "session", None)
        controller = getattr(session, "kernel_controller", None) if session is not None else None
        if controller is None or not hasattr(controller, "is_alive"):
            return True
        if controller.is_alive() and session is not None:
            try:
                session.stop_future(gracefully=False)
            except Exception:
                pass
        remaining = deadline - time.monotonic()
        if controller.is_alive() and remaining > 0:
            controller.join(timeout=remaining)
        return not controller.is_alive()
