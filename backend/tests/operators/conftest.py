import os
import time
from pathlib import Path

import pytest

from minerva.compute.models import EngineEnvironment
from minerva.harness import Harness
from minerva.harness.execution import TaskCaller
from minerva.registry import load_registry
from minerva.runtime.reuse_pool import create_kernel_pool
from minerva.runtime.wolfram_kernel import WolframKernel
from minerva.worker.standalone import StandaloneWorker

REGISTRY = load_registry(Path(__file__).resolve().parents[2] / "registry" / "operators.yaml")
DSN = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql://minerva:minerva@127.0.0.1:5432/minerva_test",
)


@pytest.fixture(scope="session")
def worker():
    store = Harness(DSN, schema="operator_acceptance")
    store.drop_schema()
    store.init_schema()
    environment = EngineEnvironment(
        engine_version="15.0.0 for Linux x86 (64-bit) (May 26, 2026)",
        system_id="Linux-x86-64",
    )
    pool = create_kernel_pool(WolframKernel, size=1, environment=environment)
    pool.start()
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline and pool.health()["ready"] < 1:
        time.sleep(0.05)
    if pool.health()["ready"] < 1:
        pool.close()
        raise RuntimeError(pool.health())
    try:
        standalone = StandaloneWorker(REGISTRY, environment=environment, pool=pool)
        yield TaskCaller(store, standalone)
    finally:
        pool.close()
        store.drop_schema()
