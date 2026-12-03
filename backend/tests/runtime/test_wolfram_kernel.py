import threading

import pytest
import subprocess

from minerva.runtime.wolfram_kernel import (
    ExitConfirmingKernelController,
    GROWING_CACHE_CATEGORIES,
    KernelStartError,
    WolframKernel,
    cleanup_expression,
    evaluation_expression,
    growing_cache_bound_code,
)


SCOPE = "Minerva`Task" + "a" * 32 + "`"


def test_evaluation_wrapper_preserves_milliseconds_and_captures_value():
    expression = evaluation_expression(b"8:C\x02", wall_time_ms=250)
    rendered = repr(expression)
    assert "0.25" in rendered
    assert "BinaryDeserialize" in rendered
    assert "HoldComplete" in rendered
    assert "With" in rendered
    assert "BinarySerialize" in rendered


def test_cleanup_targets_each_nested_task_bucket_and_rejects_unsafe_scope():
    strings = []

    def visit(value):
        if isinstance(value, str):
            strings.append(value)
        elif hasattr(value, "head"):
            visit(value.head)
            for argument in value.args:
                visit(argument)

    expression = cleanup_expression(SCOPE)
    visit(expression)
    for bucket in ("S", "P", "Q", "G"):
        assert SCOPE + bucket + "`*" in strings
    assert SCOPE + "*" in strings
    rendered = repr(expression)
    assert "Remove" in rendered
    assert "Quiet" not in rendered
    assert "rmnsm" not in rendered
    assert "ClearSystemCache" not in rendered
    with pytest.raises(ValueError, match="scope"):
        cleanup_expression("Global`")


def test_termination_escalates_after_subprocess_wait_timeout():
    class Process:
        def __init__(self):
            self.stopped = False
            self.killed = False

        def poll(self):
            return 0 if self.stopped else None

        def terminate(self):
            pass

        def wait(self, *, timeout):
            if not self.killed:
                raise subprocess.TimeoutExpired("kernel", timeout)
            self.stopped = True

        def kill(self):
            self.killed = True

    process = Process()
    kernel = WolframKernel.__new__(WolframKernel)
    kernel.process = process
    assert kernel.terminate(timeout_ms=10) is True
    assert process.killed


def test_terminate_joins_the_non_daemon_controller_thread():
    from queue import Queue

    queue = Queue()

    class Controller(threading.Thread):
        def run(self):
            queue.get()

    controller = Controller()
    controller.start()

    class Session:
        def stop_future(self, gracefully=False):
            queue.put(None)

    kernel = WolframKernel.__new__(WolframKernel)
    kernel.process = type("Process", (), {"poll": lambda self: 0})()
    kernel.session = Session()
    kernel.session.kernel_controller = controller
    assert kernel.terminate(timeout_ms=1000) is True
    assert controller.is_alive() is False


def test_stop_waits_for_exit_before_forgetting_the_process():
    class Process:
        def __init__(self):
            self.pid = 123
            self.returncode = None

        def poll(self):
            return self.returncode

        def kill(self):
            self.killed = True

        def wait(self, timeout=None):
            if self.returncode is None:
                self.returncode = -9
            return self.returncode

    process = Process()
    controller = ExitConfirmingKernelController.__new__(ExitConfirmingKernelController)
    controller._state_lock = threading.RLock()
    controller.trigger_termination_requested = threading.Event()
    controller.kernel_socket_out = None
    controller.kernel_socket_in = None
    controller.kernel_logger = None
    controller._stdin = None
    controller._stdout = None
    controller._stderr = None
    controller.parameters = {}
    controller.kernel_proc = process
    controller._kernel_stop(gracefully=False)
    assert process.poll() is not None
    assert controller.kernel_proc is None


def test_failed_start_reaps_child_before_the_error_escapes(monkeypatch):
    child = subprocess.Popen(["sleep", "30"])

    class Session:
        def __init__(self, *args, **kwargs):
            self.kernel_controller = type("Controller", (), {"kernel_proc": child})()

        def start(self):
            raise RuntimeError("Failed to communicate with kernel")

    monkeypatch.setattr("wolframclient.evaluation.WolframLanguageSession", Session)
    try:
        with pytest.raises(RuntimeError, match="Failed to communicate"):
            WolframKernel(terminate_timeout_ms=500)
        assert child.poll() is not None
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=2)


def test_failed_start_joins_the_controller_thread(monkeypatch):
    from queue import Queue

    child = subprocess.Popen(["sleep", "30"])
    queue = Queue()

    class Controller(threading.Thread):
        def __init__(self):
            super().__init__()
            self.kernel_proc = child

        def run(self):
            queue.get()

    controller = Controller()
    controller.start()

    class Session:
        def __init__(self, *args, **kwargs):
            self.kernel_controller = controller

        def start(self):
            raise RuntimeError("Failed to communicate with kernel")

        def stop_future(self, gracefully=False):
            queue.put(None)

    monkeypatch.setattr("wolframclient.evaluation.WolframLanguageSession", Session)
    try:
        with pytest.raises(RuntimeError, match="Failed to communicate"):
            WolframKernel(terminate_timeout_ms=1000)
        assert child.poll() is not None
        assert controller.is_alive() is False
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=2)
        if controller.is_alive():
            queue.put(None)
            controller.join(timeout=1)


def test_failed_start_reports_a_controller_that_does_not_exit(monkeypatch):
    release = threading.Event()
    child = subprocess.Popen(["sleep", "30"])

    class Controller(threading.Thread):
        def __init__(self):
            super().__init__()
            self.kernel_proc = child

        def run(self):
            release.wait(5)

    controller = Controller()
    controller.start()

    class Session:
        def __init__(self, *args, **kwargs):
            self.kernel_controller = controller

        def start(self):
            raise RuntimeError("Failed to communicate with kernel")

        def stop_future(self, gracefully=False):
            return None

    monkeypatch.setattr("wolframclient.evaluation.WolframLanguageSession", Session)
    try:
        with pytest.raises(KernelStartError) as raised:
            WolframKernel(terminate_timeout_ms=80)
        assert raised.value.exit_confirmed is True
        assert raised.value.controller_stopped is False
        assert child.poll() is not None
        assert controller.is_alive() is True
    finally:
        release.set()
        controller.join(timeout=1)
        if child.poll() is None:
            child.kill()
            child.wait(timeout=2)


def test_unconfirmed_start_failure_exposes_the_live_process(monkeypatch):
    class Stuck:
        def poll(self):
            return None

        def terminate(self):
            return None

        def kill(self):
            return None

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired("kernel", timeout or 0)

    class Session:
        def __init__(self, *args, **kwargs):
            self.kernel_controller = type("Controller", (), {"kernel_proc": Stuck()})()

        def start(self):
            raise RuntimeError("Failed to communicate with kernel")

    monkeypatch.setattr("wolframclient.evaluation.WolframLanguageSession", Session)
    with pytest.raises(KernelStartError) as raised:
        WolframKernel(terminate_timeout_ms=20)
    assert raised.value.exit_confirmed is False
    assert raised.value.kernel.process.poll() is None


def test_successful_start_uses_the_controller_process_handle(monkeypatch):
    process = type("Process", (), {"pid": 42, "poll": lambda self: None})()
    seen = {}

    class Session:
        def __init__(self, *args, **kwargs):
            seen["controller_class"] = kwargs.get("controller_class")
            self.kernel_controller = type("Controller", (), {"kernel_proc": process})()

        def start(self):
            return None

        def evaluate(self, expr):
            text = str(expr)
            seen.setdefault("evaluated", []).append(text)
            if "CacheOptions" in text:
                return True
            if "SystemID" in text:
                return "Linux-x86-64"
            return "15.0.0 for test"

    monkeypatch.setattr("wolframclient.evaluation.WolframLanguageSession", Session)
    kernel = WolframKernel()
    assert seen["controller_class"] is ExitConfirmingKernelController
    assert kernel.process is process
    assert kernel.pid == 42
    assert kernel.environment.system_id == "Linux-x86-64"
    bound = growing_cache_bound_code()
    assert "ClearSystemCache" not in bound
    assert seen["evaluated"][0] == f"({bound})"
    for name in GROWING_CACHE_CATEGORIES:
        assert f'"{name}" -> {{"Cache" -> False}}' in bound
