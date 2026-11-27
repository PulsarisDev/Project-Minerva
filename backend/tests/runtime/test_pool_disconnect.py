import importlib.util
import socket
import threading
import time
from pathlib import Path

import pytest


def load_server():
    path = Path(__file__).resolve().parents[3] / "deploy" / "wolfram-pool" / "server.py"
    spec = importlib.util.spec_from_file_location("wolfram_pool_server", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_closed_socket_is_a_disconnect_and_an_open_socket_is_not():
    server = load_server()
    left, right = socket.socketpair()
    try:
        assert server.client_disconnected(left) is False
        right.close()
        assert server.client_disconnected(left) is True
    finally:
        left.close()


def test_disconnect_aborts_before_the_wall_clock_deadline():
    server = load_server()
    stop = threading.Event()
    thread = threading.Thread(target=stop.wait, args=(30,))
    thread.start()
    aborted = []
    started = time.monotonic()
    with pytest.raises(ConnectionError):
        server.wait_for(thread, started + 30, lambda: True, lambda: aborted.append(stop.set()))
    thread.join(1)
    assert aborted
    assert time.monotonic() - started < 2


def test_deadline_aborts_when_the_client_is_still_connected():
    server = load_server()
    stop = threading.Event()
    thread = threading.Thread(target=stop.wait, args=(30,))
    thread.start()
    with pytest.raises(TimeoutError):
        server.wait_for(thread, time.monotonic() - 1, lambda: False, stop.set)
    thread.join(1)
    assert not thread.is_alive()
