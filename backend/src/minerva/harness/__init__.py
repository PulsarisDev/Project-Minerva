import json
import uuid
from dataclasses import dataclass
from typing import Any

import psycopg

from minerva.ir import IRError, _check_value


class HarnessError(Exception):
    pass


@dataclass
class Record:
    ref: str
    kind: str
    payload: dict[str, Any]
    status: str
    validity: list[Any]
    provenance: dict[str, Any]
    version: int


class Harness:
    def __init__(self, dsn: str, schema: str = "public") -> None:
        self.dsn = dsn
        self.schema = schema

    def init_schema(self) -> None:
        statements = [
            f'CREATE SCHEMA IF NOT EXISTS "{self.schema}"',
            f"""
            CREATE TABLE IF NOT EXISTS "{self.schema}".sessions (
                session_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                active_assumptions_ref TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                closed_at TIMESTAMPTZ
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS "{self.schema}".session_records (
                record_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES "{self.schema}".sessions(session_id),
                record_ref TEXT NOT NULL,
                version INTEGER NOT NULL,
                record_kind TEXT NOT NULL,
                operator TEXT,
                verification_status TEXT NOT NULL,
                payload_json JSONB NOT NULL,
                validity_conditions_json JSONB NOT NULL,
                provenance_json JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                UNIQUE (session_id, record_ref)
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS "{self.schema}".record_dependencies (
                record_id TEXT NOT NULL REFERENCES "{self.schema}".session_records(record_id),
                depends_on_record_id TEXT NOT NULL REFERENCES "{self.schema}".session_records(record_id),
                PRIMARY KEY (record_id, depends_on_record_id)
            )
            """,
        ]
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            for statement in statements:
                conn.execute(statement)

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

    def close_session(self, session_id: str) -> None:
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute(
                f'UPDATE "{self.schema}".sessions SET status = %s, closed_at = now() WHERE session_id = %s',
                ("closed", session_id),
            )

    def commit_record(
        self,
        session_id: str,
        *,
        ref: str,
        kind: str,
        payload: dict[str, Any],
        status: str,
        validity: list[Any],
        provenance: dict[str, Any],
        operator: str | None = None,
        dependencies: list[str] | None = None,
    ) -> Record:
        record_id = str(uuid.uuid4())
        with psycopg.connect(self.dsn) as conn:
            version = conn.execute(
                f'SELECT COALESCE(MAX(version), 0) + 1 FROM "{self.schema}".session_records WHERE session_id = %s',
                (session_id,),
            ).fetchone()[0]
            conn.execute(
                f"""
                INSERT INTO "{self.schema}".session_records (
                    record_id, session_id, record_ref, version, record_kind, operator,
                    verification_status, payload_json, validity_conditions_json, provenance_json
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb)
                """,
                (
                    record_id,
                    session_id,
                    ref,
                    version,
                    kind,
                    operator,
                    status,
                    json.dumps(payload),
                    json.dumps(validity),
                    json.dumps(provenance),
                ),
            )
            for dependency in dependencies or []:
                depends_on = conn.execute(
                    f'SELECT record_id FROM "{self.schema}".session_records WHERE session_id = %s AND record_ref = %s',
                    (session_id, dependency),
                ).fetchone()
                if depends_on is None:
                    raise HarnessError("isolation: dependency is not visible in this session")
                conn.execute(
                    f'INSERT INTO "{self.schema}".record_dependencies (record_id, depends_on_record_id) VALUES (%s, %s)',
                    (record_id, depends_on[0]),
                )
            conn.commit()
        return self.resolve(session_id, ref)

    def commit_function(
        self,
        session_id: str,
        *,
        ref: str,
        name: str,
        args: list[str],
        body: Any,
    ) -> Record:
        try:
            _check_value(body, depth=1)
            for symbol in [name, *args]:
                if not str(symbol).isidentifier():
                    raise IRError(f"whitelist rejected symbol: {symbol}")
        except IRError as exc:
            raise HarnessError(str(exc)) from exc
        return self.commit_record(
            session_id,
            ref=ref,
            kind="function_def",
            payload={"name": name, "args": args, "body": body},
            status="verified",
            validity=[],
            provenance={"constructed_by": "worker"},
        )

    def set_assumptions(self, session_id: str, assumptions: list[Any]) -> None:
        ref = f"assumptions-{uuid.uuid4().hex[:8]}"
        self.commit_record(
            session_id,
            ref=ref,
            kind="assumption_set",
            payload={"assumptions": assumptions},
            status="verified",
            validity=assumptions,
            provenance={"kind": "session_assumptions"},
        )
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute(
                f'UPDATE "{self.schema}".sessions SET active_assumptions_ref = %s WHERE session_id = %s',
                (ref, session_id),
            )

    def active_assumptions(self, session_id: str) -> list[Any]:
        with psycopg.connect(self.dsn) as conn:
            row = conn.execute(
                f'SELECT active_assumptions_ref FROM "{self.schema}".sessions WHERE session_id = %s',
                (session_id,),
            ).fetchone()
        if row is None or row[0] is None:
            return []
        return self.resolve(session_id, row[0]).payload["assumptions"]

    def resolve(self, session_id: str, ref: str, *, require_verified: bool = False) -> Record:
        with psycopg.connect(self.dsn) as conn:
            row = conn.execute(
                f"""
                SELECT record_ref, record_kind, payload_json, verification_status,
                       validity_conditions_json, provenance_json, version
                FROM "{self.schema}".session_records
                WHERE session_id = %s AND record_ref = %s
                """,
                (session_id, ref),
            ).fetchone()
        if row is None:
            raise HarnessError("isolation: record is not visible in this session")
        record = Record(
            ref=row[0],
            kind=row[1],
            payload=row[2],
            status=row[3],
            validity=row[4],
            provenance=row[5],
            version=row[6],
        )
        if require_verified and record.status != "verified":
            raise HarnessError("not verified")
        return record
