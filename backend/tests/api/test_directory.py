from pathlib import Path

from fastapi.testclient import TestClient

from minerva.registry import load_registry
from minerva.api import create_app

REGISTRY = Path(__file__).resolve().parents[2] / "registry" / "operators.yaml"


def _client() -> TestClient:
    return TestClient(create_app(load_registry(REGISTRY)))


def test_json_directory_matches_the_registry_exactly():
    registry = load_registry(REGISTRY)
    response = _client().get("/api/operators")
    assert response.status_code == 200
    payload = response.json()
    assert [item["name"] for item in payload] == [operator.name for operator in registry.operators]
    simplify = next(item for item in payload if item["name"] == "simplify")
    assert simplify["verification"]["mode"] == "symbolic_identity"
    assert simplify["parameters"][0]["name"] == "expr"


def test_html_directory_lists_every_operator_and_does_not_call_a_kernel():
    response = _client().get("/")
    assert response.status_code == 200
    body = response.text
    for name in ("simplify", "pde", "eigensystem"):
        assert name in body
    assert "kernel" not in body.lower()


def test_directory_rejects_operator_mutation():
    client = _client()
    for method in ("post", "put", "delete"):
        response = getattr(client, method)("/api/operators")
        assert response.status_code == 405
