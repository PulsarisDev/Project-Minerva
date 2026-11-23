import os
from pathlib import Path

import pytest

from minerva.harness import Harness
from minerva.registry import load_registry
from minerva.runtime.client import HttpKernelRuntime
from minerva.worker import Worker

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
    yield Worker(
        REGISTRY,
        store,
        HttpKernelRuntime(os.environ.get("WOLFRAM_POOL_URL", "http://127.0.0.1:8088")),
    )
    store.drop_schema()
