import json
import uuid
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import IsolationLevel

from minerva.compute.models import EvidenceSummary
from minerva.ir.canonical import payload_hash_bytes, payload_hash_json, record_hash
from minerva.ir.models import IRError, parse_ast
from minerva.ir.validator import walk_ast


class HarnessError(Exception):
    pass


@dataclass
class Record:
    record_id: str
    session_id: str
    kind: str
    type_spec: dict[str, Any]
    payload: dict[str, Any]
    payload_wxf: bytes | None
    payload_hash: str
    record_hash: str
    validity: list[Any]
    relation: str | None
    series_semantics: str | None
    acceptance_status: str
    acceptance_basis: str
    manifest_id: str | None
    evidence: EvidenceSummary | None = None


class Harness:
    def __init__(self, dsn: str, schema: str = "public") -> None:
        self.dsn = dsn
        self.schema = schema

    def init_schema(self) -> None:
        schema = self.schema
        statements = [
            f'CREATE SCHEMA IF NOT EXISTS "{schema}"',
            f"""
            CREATE TABLE IF NOT EXISTS "{schema}".sessions (
                session_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                current_context_revision INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                closed_at TIMESTAMPTZ
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS "{schema}".context_revisions (
                session_id TEXT NOT NULL REFERENCES "{schema}".sessions(session_id),
                revision INTEGER NOT NULL,
                symbols_json JSONB NOT NULL,
                assumptions_json JSONB NOT NULL,
                aliases_json JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (session_id, revision)
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS "{schema}".tasks (
                session_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                canonicalization_version TEXT NOT NULL,
                defaults_version TEXT NOT NULL,
                request_hash TEXT NOT NULL,
                manifest_id TEXT,
                execution_status TEXT NOT NULL,
                solver_outcome TEXT,
                output_commit_status TEXT NOT NULL,
                result_json JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (session_id, task_id)
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS "{schema}".execution_manifests (
                manifest_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                context_revision INTEGER,
                manifest_json JSONB NOT NULL,
                content_hash TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS "{schema}".attempts (
                attempt_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                manifest_id TEXT NOT NULL,
                attempt_number INTEGER NOT NULL,
                execution_status TEXT NOT NULL,
                diagnostics_json JSONB NOT NULL,
                started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                finished_at TIMESTAMPTZ,
                UNIQUE (session_id, task_id, attempt_number)
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS "{schema}".session_records (
                record_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES "{schema}".sessions(session_id),
                kind TEXT NOT NULL,
                type_json JSONB NOT NULL,
                payload_json JSONB NOT NULL,
                payload_wxf BYTEA,
                payload_hash TEXT NOT NULL,
                record_hash TEXT NOT NULL,
                validity_json JSONB NOT NULL,
                relation_json JSONB,
                series_semantics TEXT,
                acceptance_status TEXT NOT NULL,
                acceptance_basis TEXT NOT NULL,
                manifest_id TEXT,
                display_json JSONB NOT NULL,
                evidence_json JSONB,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS "{schema}".record_dependencies (
                record_id TEXT NOT NULL REFERENCES "{schema}".session_records(record_id),
                depends_on_record_id TEXT NOT NULL REFERENCES "{schema}".session_records(record_id),
                dependency_kind TEXT NOT NULL CHECK (dependency_kind IN ('reconstruction', 'provenance')),
                PRIMARY KEY (record_id, depends_on_record_id, dependency_kind)
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS "{schema}".verification_checks (
                check_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                manifest_id TEXT,
                attempt_id TEXT,
                operator_id TEXT NOT NULL,
                method TEXT NOT NULL,
                method_version TEXT NOT NULL,
                proposition_json JSONB NOT NULL,
                assumptions_json JSONB NOT NULL,
                status TEXT NOT NULL,
                evidence_kind TEXT NOT NULL,
                scope TEXT NOT NULL,
                numeric_config_json JSONB,
                diagnostics_json JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS "{schema}".verification_check_subjects (
                check_id TEXT NOT NULL REFERENCES "{schema}".verification_checks(check_id),
                record_id TEXT NOT NULL,
                record_hash TEXT NOT NULL,
                role TEXT NOT NULL,
                PRIMARY KEY (check_id, record_id, role)
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS "{schema}".record_acceptance_events (
                event_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                record_id TEXT NOT NULL REFERENCES "{schema}".session_records(record_id),
                record_hash TEXT NOT NULL,
                acceptance_status TEXT NOT NULL,
                acceptance_basis TEXT NOT NULL,
                policy_version TEXT NOT NULL,
                check_ids_json JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """,
        ]
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            for statement in statements:
                conn.execute(statement)
            conn.execute(
                f'ALTER TABLE "{schema}".session_records ADD COLUMN IF NOT EXISTS evidence_json JSONB',
            )

    def drop_schema(self) -> None:
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute(f'DROP SCHEMA IF EXISTS "{self.schema}" CASCADE')

    def create_session(self) -> str:
        session_id = str(uuid.uuid4())
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute(
                f'INSERT INTO "{self.schema}".sessions (session_id, status) VALUES (%s, %s)',
                (session_id, "active"),
            )
        return session_id

    def create_context_revision(
        self,
        session_id: str,
        *,
        expected_revision: int,
        symbols: dict[str, Any],
        shared_assumptions: list[Any],
        aliases: dict[str, str] | None = None,
    ) -> int:
        self._require_session(session_id)
        for assumption in shared_assumptions:
            parse_ast(assumption)
        revision = expected_revision + 1
        with psycopg.connect(self.dsn) as conn:
            updated = conn.execute(
                f"""
                UPDATE "{self.schema}".sessions
                SET current_context_revision = %s
                WHERE session_id = %s AND current_context_revision = %s AND status = 'active'
                """,
                (revision, session_id, expected_revision),
            )
            if updated.rowcount != 1:
                raise HarnessError("context revision conflict")
            conn.execute(
                f"""
                INSERT INTO "{self.schema}".context_revisions
                (session_id, revision, symbols_json, assumptions_json, aliases_json)
                VALUES (%s, %s, %s::jsonb, %s::jsonb, %s::jsonb)
                """,
                (
                    session_id,
                    revision,
                    json.dumps(symbols),
                    json.dumps(shared_assumptions),
                    json.dumps(aliases or {}),
                ),
            )
            conn.commit()
        return revision

    def context_at(self, session_id: str, revision: int) -> dict[str, Any]:
        with psycopg.connect(self.dsn) as conn:
            row = conn.execute(
                f"""
                SELECT symbols_json, assumptions_json, aliases_json
                FROM "{self.schema}".context_revisions
                WHERE session_id = %s AND revision = %s
                """,
                (session_id, revision),
            ).fetchone()
        if row is None:
            raise HarnessError("isolation: context is not visible in this session")
        return {"revision": revision, "symbols": row[0], "assumptions": row[1], "aliases": row[2]}

    def current_revision(self, session_id: str) -> int:
        self._require_session(session_id)
        with psycopg.connect(self.dsn) as conn:
            row = conn.execute(
                f'SELECT current_context_revision FROM "{self.schema}".sessions WHERE session_id = %s',
                (session_id,),
            ).fetchone()
        return int(row[0])

    def register_record(
        self,
        session_id: str,
        *,
        context_revision: int,
        kind: str,
        payload: dict[str, Any],
        type_spec: dict[str, Any] | None = None,
        validity: list[Any] | None = None,
        reconstruction_dependencies: list[str] | None = None,
    ) -> Record:
        if kind not in {"expression", "vector", "matrix", "function", "series"}:
            raise HarnessError("unsupported registration kind")
        forbidden = {"acceptance_status", "acceptance_basis", "verification_passed", "analytic_taylor"}
        if forbidden & set(payload):
            raise HarnessError("registration cannot assert verification or analyticity")
        context = self.context_at(session_id, context_revision)
        symbols = context["symbols"]
        stored = dict(payload)
        dependencies = list(reconstruction_dependencies or [])
        if kind == "function":
            stored["free_symbols"] = _free_symbols(payload["body"], {item["id"] for item in payload["parameters"]})
            walk_ast(
                parse_ast(payload["body"]),
                symbols=symbols,
                inputs=set(),
                params={item["id"] for item in payload["parameters"]},
                branch_params=set(),
                depth=1,
            )
        elif kind == "series":
            if payload.get("series_semantics") == "analytic_taylor":
                raise HarnessError("analytic_taylor cannot be self-declared")
            parse_ast(payload["point"])
        else:
            parse_ast(payload["value"] if "value" in payload else payload)
            if "value" in payload:
                walk_ast(parse_ast(payload["value"]), symbols=symbols, inputs=set(), params=set(), branch_params=set(), depth=1)
        for dependency in dependencies:
            dependency_record = self.read_record(session_id, dependency, role="premise")
            if dependency_record.acceptance_status != "accepted":
                raise HarnessError("not accepted")
            defines = (dependency_record.payload or {}).get("defines")
            if not isinstance(defines, str) or not defines.startswith("sym_") or defines not in symbols:
                raise HarnessError("reconstruction dependency must define a declared sym_ symbol")
        digest = payload_hash_json(stored)
        dependencies_hash = [
            {"record_id": dependency, "record_hash": self.read_record(session_id, dependency, role="premise").record_hash}
            for dependency in dependencies
        ]
        content_hash = record_hash(
            payload_hash=digest,
            kind=kind,
            type_spec=type_spec or {},
            validity=validity or [],
            relation=None,
            series_semantics=stored.get("series_semantics"),
            symbol_map={},
            reconstruction_dependencies=dependencies_hash,
        )
        record_id = str(uuid.uuid4())
        with psycopg.connect(self.dsn) as conn:
            self._insert_record(
                conn,
                record_id=record_id,
                session_id=session_id,
                kind=kind,
                type_spec=type_spec or {},
                payload=stored,
                payload_wxf=None,
                payload_hash=digest,
                content_hash=content_hash,
                validity=validity or [],
                relation=None,
                series_semantics=stored.get("series_semantics"),
                acceptance_status="accepted",
                acceptance_basis="input_definition",
                manifest_id=None,
                check_ids=[],
            )
            for dependency in dependencies:
                conn.execute(
                    f"""
                    INSERT INTO "{self.schema}".record_dependencies
                    (record_id, depends_on_record_id, dependency_kind) VALUES (%s, %s, 'reconstruction')
                    """,
                    (record_id, dependency),
                )
            conn.commit()
        return self.read_record(session_id, record_id, role="premise")

    def read_record(self, session_id: str, record_id: str, *, role: str = "premise") -> Record:
        with psycopg.connect(self.dsn) as conn:
            row = conn.execute(
                f"""
                SELECT record_id, session_id, kind, type_json, payload_json, payload_wxf, payload_hash,
                       record_hash, validity_json, relation_json, series_semantics, acceptance_status,
                       acceptance_basis, manifest_id, evidence_json
                FROM "{self.schema}".session_records
                WHERE session_id = %s AND record_id = %s
                """,
                (session_id, record_id),
            ).fetchone()
        if row is None:
            raise HarnessError("isolation: record is not visible in this session")
        record = _record_from_row(row)
        if role == "premise" and record.acceptance_status != "accepted":
            raise HarnessError("not accepted")
        if role not in {"premise", "verification_subject"}:
            raise HarnessError(f"unknown read role: {role}")
        return record

    def find_task(self, session_id: str, task_id: str) -> dict[str, Any] | None:
        with psycopg.connect(self.dsn) as conn:
            row = conn.execute(
                f"""
                SELECT request_hash, canonicalization_version, defaults_version, manifest_id,
                       execution_status, solver_outcome, output_commit_status, result_json
                FROM "{self.schema}".tasks
                WHERE session_id = %s AND task_id = %s
                """,
                (session_id, task_id),
            ).fetchone()
        if row is None:
            return None
        return {
            "request_hash": row[0],
            "canonicalization_version": row[1],
            "defaults_version": row[2],
            "manifest_id": row[3],
            "execution_status": row[4],
            "solver_outcome": row[5],
            "output_commit_status": row[6],
            "result": row[7],
        }

    def reconstruction_records(self, session_id: str, record_id: str) -> list[Record]:
        found: list[Record] = []
        seen: set[str] = set()
        pending = [record_id]
        while pending:
            current = pending.pop()
            for edge in self.dependencies(current):
                dependency = edge["record_id"]
                if edge["kind"] != "reconstruction" or dependency in seen:
                    continue
                seen.add(dependency)
                found.append(self.read_record(session_id, dependency, role="premise"))
                pending.append(dependency)
        return found

    def subjects(self, check_id: str) -> list[dict[str, str]]:
        with psycopg.connect(self.dsn) as conn:
            rows = conn.execute(
                f"""
                SELECT record_id, record_hash, role
                FROM "{self.schema}".verification_check_subjects
                WHERE check_id = %s
                ORDER BY role, record_id
                """,
                (check_id,),
            ).fetchall()
        return [{"record_id": row[0], "record_hash": row[1], "role": row[2]} for row in rows]

    def dependencies(self, record_id: str) -> list[dict[str, str]]:
        with psycopg.connect(self.dsn) as conn:
            rows = conn.execute(
                f"""
                SELECT depends_on_record_id, dependency_kind
                FROM "{self.schema}".record_dependencies
                WHERE record_id = %s
                ORDER BY dependency_kind, depends_on_record_id
                """,
                (record_id,),
            ).fetchall()
        return [{"record_id": row[0], "kind": row[1]} for row in rows]

    def count_attempts(self, session_id: str, task_id: str) -> int:
        with psycopg.connect(self.dsn) as conn:
            row = conn.execute(
                f'SELECT COUNT(*) FROM "{self.schema}".attempts WHERE session_id = %s AND task_id = %s',
                (session_id, task_id),
            ).fetchone()
        return int(row[0])

    def begin_task(
        self,
        session_id: str,
        task_id: str,
        *,
        request_hash: str,
        canonicalization_version: str,
        defaults_version: str,
        context_revision: int | None,
        manifest: dict[str, Any],
    ) -> dict[str, str]:
        manifest_id = str(uuid.uuid4())
        attempt_id = str(uuid.uuid4())
        with psycopg.connect(self.dsn) as conn:
            conn.isolation_level = IsolationLevel.REPEATABLE_READ
            conn.execute(
                f"""
                INSERT INTO "{self.schema}".execution_manifests
                (manifest_id, session_id, task_id, context_revision, manifest_json, content_hash)
                VALUES (%s, %s, %s, %s, %s::jsonb, %s)
                """,
                (manifest_id, session_id, task_id, context_revision, json.dumps(manifest), manifest["content_hash"]),
            )
            conn.execute(
                f"""
                INSERT INTO "{self.schema}".tasks (
                    session_id, task_id, canonicalization_version, defaults_version, request_hash,
                    manifest_id, execution_status, output_commit_status, result_json
                ) VALUES (%s, %s, %s, %s, %s, %s, 'running', 'not_committed', '{{}}'::jsonb)
                """,
                (session_id, task_id, canonicalization_version, defaults_version, request_hash, manifest_id),
            )
            conn.execute(
                f"""
                INSERT INTO "{self.schema}".attempts
                (attempt_id, session_id, task_id, manifest_id, attempt_number, execution_status, diagnostics_json)
                VALUES (%s, %s, %s, %s, 1, 'running', '[]'::jsonb)
                """,
                (attempt_id, session_id, task_id, manifest_id),
            )
            conn.commit()
        return {"manifest_id": manifest_id, "attempt_id": attempt_id}

    def start_retry(self, session_id: str, task_id: str) -> dict[str, Any]:
        existing = self.find_task(session_id, task_id)
        if existing is None:
            raise HarnessError("unknown task")
        if existing["execution_status"] not in {"timed_out", "engine_failed", "resource_exceeded"}:
            raise HarnessError("retry is only available for transient failures")
        attempt_id = str(uuid.uuid4())
        with psycopg.connect(self.dsn) as conn:
            number = conn.execute(
                f'SELECT COALESCE(MAX(attempt_number), 0) + 1 FROM "{self.schema}".attempts WHERE session_id = %s AND task_id = %s',
                (session_id, task_id),
            ).fetchone()[0]
            conn.execute(
                f"""
                INSERT INTO "{self.schema}".attempts
                (attempt_id, session_id, task_id, manifest_id, attempt_number, execution_status, diagnostics_json)
                VALUES (%s, %s, %s, %s, %s, 'running', '[]'::jsonb)
                """,
                (attempt_id, session_id, task_id, existing["manifest_id"], number),
            )
            manifest = conn.execute(
                f'SELECT manifest_json, context_revision FROM "{self.schema}".execution_manifests WHERE manifest_id = %s',
                (existing["manifest_id"],),
            ).fetchone()
            conn.commit()
        return {"attempt_id": attempt_id, "manifest": manifest[0], "context_revision": manifest[1]}

    def finish_task(
        self,
        session_id: str,
        task_id: str,
        *,
        attempt_id: str,
        execution_status: str,
        solver_outcome: str | None,
        output_commit_status: str,
        result: dict[str, Any],
        records: list[dict[str, Any]] | None = None,
        checks: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        with psycopg.connect(self.dsn) as conn:
            current = conn.execute(
                f"""
                SELECT output_commit_status FROM "{self.schema}".tasks
                WHERE session_id = %s AND task_id = %s
                FOR UPDATE
                """,
                (session_id, task_id),
            ).fetchone()
            if current is None:
                raise HarnessError("unknown task")
            if current[0] == "committed" or (output_commit_status == "committed" and current[0] != "not_committed"):
                raise HarnessError("task output already committed")
            written = []
            if output_commit_status == "committed":
                for record in records or []:
                    self._insert_record(conn, session_id=session_id, **record)
                    written.append(record["record_id"])
                    for dependency in record.get("provenance_dependencies", []):
                        conn.execute(
                            f"""
                            INSERT INTO "{self.schema}".record_dependencies
                            (record_id, depends_on_record_id, dependency_kind) VALUES (%s, %s, 'provenance')
                            """,
                            (record["record_id"], dependency),
                        )
                    for dependency in record.get("reconstruction_dependencies", []):
                        conn.execute(
                            f"""
                            INSERT INTO "{self.schema}".record_dependencies
                            (record_id, depends_on_record_id, dependency_kind) VALUES (%s, %s, 'reconstruction')
                            """,
                            (record["record_id"], dependency),
                        )
                for check in checks or []:
                    conn.execute(
                        f"""
                        INSERT INTO "{self.schema}".verification_checks (
                            check_id, session_id, manifest_id, attempt_id, operator_id, method, method_version,
                            proposition_json, assumptions_json, status, evidence_kind, scope, numeric_config_json, diagnostics_json
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s, %s::jsonb, %s::jsonb)
                        """,
                        (
                            check["check_id"],
                            session_id,
                            check.get("manifest_id"),
                            attempt_id,
                            check["operator_id"],
                            check["method"],
                            check["method_version"],
                            json.dumps(check.get("proposition")),
                            json.dumps(check.get("assumptions", [])),
                            check["status"],
                            check["evidence_kind"],
                            check["scope"],
                            json.dumps(check.get("numeric_config") or None) if check.get("numeric_config") else None,
                            json.dumps(check.get("diagnostics", [])),
                        ),
                    )
                    for subject in check.get("subjects", []):
                        conn.execute(
                            f"""
                            INSERT INTO "{self.schema}".verification_check_subjects
                            (check_id, record_id, record_hash, role) VALUES (%s, %s, %s, %s)
                            """,
                            (check["check_id"], subject["record_id"], subject["record_hash"], subject["role"]),
                        )
            conn.execute(
                f"""
                UPDATE "{self.schema}".tasks
                SET execution_status = %s, solver_outcome = %s, output_commit_status = %s,
                    result_json = %s::jsonb, updated_at = now()
                WHERE session_id = %s AND task_id = %s
                """,
                (execution_status, solver_outcome, output_commit_status, json.dumps(result), session_id, task_id),
            )
            conn.execute(
                f"""
                UPDATE "{self.schema}".attempts
                SET execution_status = %s, finished_at = now()
                WHERE attempt_id = %s
                """,
                (execution_status, attempt_id),
            )
            conn.commit()
        return {"record_ids": written}

    def _insert_record(self, conn, **record: Any) -> None:
        conn.execute(
            f"""
            INSERT INTO "{self.schema}".session_records (
                record_id, session_id, kind, type_json, payload_json, payload_wxf, payload_hash, record_hash,
                validity_json, relation_json, series_semantics, acceptance_status, acceptance_basis, manifest_id,
                display_json, evidence_json
            ) VALUES (%s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s, %s, %s::jsonb, %s::jsonb)
            """,
            (
                record["record_id"],
                record["session_id"],
                record["kind"],
                json.dumps(record["type_spec"]),
                json.dumps(record["payload"]),
                record.get("payload_wxf"),
                record["payload_hash"],
                record["content_hash"],
                json.dumps(record["validity"]),
                json.dumps(record.get("relation")),
                record.get("series_semantics"),
                record["acceptance_status"],
                record["acceptance_basis"],
                record.get("manifest_id"),
                json.dumps(record.get("display") or {"plain": "暂无预览", "latex": "暂无预览"}),
                json.dumps(record["evidence"]) if record.get("evidence") is not None else None,
            ),
        )
        conn.execute(
            f"""
            INSERT INTO "{self.schema}".record_acceptance_events (
                event_id, session_id, record_id, record_hash, acceptance_status, acceptance_basis,
                policy_version, check_ids_json
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)
            """,
            (
                str(uuid.uuid4()),
                record["session_id"],
                record["record_id"],
                record["content_hash"],
                record["acceptance_status"],
                record["acceptance_basis"],
                record.get("policy_version", "minerva.acceptance/2"),
                json.dumps(record.get("check_ids", [])),
            ),
        )

    def _require_session(self, session_id: str) -> None:
        with psycopg.connect(self.dsn) as conn:
            row = conn.execute(
                f'SELECT status FROM "{self.schema}".sessions WHERE session_id = %s',
                (session_id,),
            ).fetchone()
        if row is None or row[0] != "active":
            raise HarnessError("isolation: session is not visible")


def _free_symbols(body: Any, parameters: set[str]) -> list[str]:
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if "sym" in node:
                found.add(node["sym"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(parse_ast(body))
    return sorted(found)


def _record_from_row(row: tuple) -> Record:
    return Record(
        record_id=row[0],
        session_id=row[1],
        kind=row[2],
        type_spec=row[3],
        payload=row[4],
        payload_wxf=bytes(row[5]) if row[5] is not None else None,
        payload_hash=row[6],
        record_hash=row[7],
        validity=row[8],
        relation=row[9],
        series_semantics=row[10],
        acceptance_status=row[11],
        acceptance_basis=row[12],
        manifest_id=row[13],
        evidence=EvidenceSummary.model_validate(row[14]) if row[14] is not None else None,
    )
