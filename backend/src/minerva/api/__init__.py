from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from minerva.registry import Registry, load_registry


def create_app(registry: Registry) -> FastAPI:
    app = FastAPI()

    def payload() -> list[dict]:
        return [operator.model_dump() for operator in registry.operators]

    @app.get("/api/operators")
    def operators() -> list[dict]:
        return payload()

    @app.get("/", response_class=HTMLResponse)
    def directory() -> str:
        rows = []
        for operator in registry.operators:
            arguments = ", ".join(
                f"{argument.name}{'*' if argument.required else ''}:{argument.type}"
                for argument in operator.arguments
            )
            ports = ", ".join(f"{port.name}:{','.join(port.kinds)}" for port in operator.ports)
            rows.append(
                "<li>"
                f"<strong>{operator.id}@{operator.version}</strong> — {operator.description} "
                f"[{arguments}] ports=[{ports}] "
                f"verification={operator.verification.method}/{operator.verification.evidence_kind}"
                "</li>"
            )
        return "<html><body><h1>Operators</h1><ul>" + "".join(rows) + "</ul></body></html>"

    return app


def app() -> FastAPI:
    root = Path(__file__).resolve().parents[3] / "registry" / "operators.yaml"
    return create_app(load_registry(root))
