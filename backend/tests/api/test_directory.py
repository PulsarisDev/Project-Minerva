from pathlib import Path

from fastapi.testclient import TestClient

from minerva.api import create_app
from minerva.registry import load_registry

REGISTRY = Path(__file__).resolve().parents[2] / "registry" / "operators.yaml"


def _client() -> TestClient:
    return TestClient(create_app(load_registry(REGISTRY)))


def test_json_directory_matches_the_registry_exactly():
    registry = load_registry(REGISTRY)
    response = _client().get("/api/operators")
    assert response.status_code == 200
    payload = response.json()
    assert [item["id"] for item in payload] == [operator.id for operator in registry.operators]
    simplify = next(item for item in payload if item["id"] == "algebra.simplify")
    assert simplify["version"] == "1"
    assert simplify["verification"]["method"] == "symbolic_identity"
    assert simplify["arguments"][0]["name"] == "expression"
    assert simplify["ports"][0]["name"] == "result"
    assert "minerva.runtime" not in response.text


def test_html_directory_lists_every_operator_and_does_not_call_a_kernel():
    response = _client().get("/")
    assert response.status_code == 200
    body = response.text
    for name in ("algebra.simplify@1", "diffeq.pde@1", "linalg.eigensystem@1"):
        assert name in body
    assert "kernel" not in body.lower()


def test_directory_rejects_operator_mutation():
    client = _client()
    for method in ("post", "put", "delete"):
        response = getattr(client, method)("/api/operators")
        assert response.status_code == 405
