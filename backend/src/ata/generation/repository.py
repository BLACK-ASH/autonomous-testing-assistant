"""SQLite repository for generated test specs and suite runs."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from ata.core.db import db_session
from ata.generation.spec import GeneratedTestSpec, canonical_json

STATUS_ORDER = {"candidate": 0, "validated": 1, "rejected": 2, "promoted": 3}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _fingerprint(spec: GeneratedTestSpec) -> str:
    import hashlib

    payload = canonical_json({
        "generation": spec.generation,
        "kind": spec.kind,
        "inputs": spec.inputs,
        "steps": spec.steps,
        "assertions": spec.assertions,
    })
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


class GeneratedTestRepository:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    def replace_specs(self, project_id: str, profile_id: str | None, specs: list[GeneratedTestSpec]) -> None:
        now = _now()
        with db_session(self.db_path) as conn:
            conn.execute("DELETE FROM generated_test_specs WHERE project_id=?", (project_id,))
            for spec in specs:
                conn.execute(
                    """
                    INSERT INTO generated_test_specs(
                        spec_id,project_id,profile_id,generation,kind,schema_version,status,fingerprint,
                        spec_json,oracle_json,provenance_json,validation_reasons_json,created_at,updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        spec.spec_id,
                        project_id,
                        profile_id,
                        spec.generation,
                        spec.kind,
                        spec.schema_version,
                        spec.validation_status,
                        _fingerprint(spec),
                        canonical_json(spec.to_dict()),
                        canonical_json(spec.oracle()),
                        canonical_json(spec.provenance),
                        canonical_json(spec.validation_reasons),
                        now,
                        now,
                    ),
                )

    def update_statuses(self, project_id: str, statuses: dict[str, tuple[str, list[str]]]) -> None:
        now = _now()
        with db_session(self.db_path) as conn:
            for spec_id, (status, reasons) in statuses.items():
                conn.execute(
                    "UPDATE generated_test_specs SET status=?, validation_reasons_json=?, updated_at=? WHERE project_id=? AND spec_id=?",
                    (status, canonical_json(reasons), now, project_id, spec_id),
                )

    def list(
        self,
        project_id: str | None = None,
        *,
        status: str | None = None,
        generation: str | None = None,
        kind: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if project_id:
            clauses.append("project_id=?")
            params.append(project_id)
        if status:
            clauses.append("status=?")
            params.append(status)
        if generation:
            clauses.append("generation=?")
            params.append(generation)
        if kind:
            clauses.append("kind=?")
            params.append(kind)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with db_session(self.db_path) as conn:
            rows = conn.execute(
                f"SELECT * FROM generated_test_specs{where} ORDER BY generation, spec_id",
                params,
            ).fetchall()
        return [self._row(r) for r in rows]

    def get(self, spec_id: str) -> dict[str, Any] | None:
        with db_session(self.db_path) as conn:
            row = conn.execute("SELECT * FROM generated_test_specs WHERE spec_id=?", (spec_id,)).fetchone()
        return self._row(row) if row else None

    def record_run(self, *, project_id: str, execution_id: str | None, action: str, summary: dict[str, Any]) -> str:
        rid = "srun_" + uuid4().hex[:16]
        with db_session(self.db_path) as conn:
            conn.execute(
                "INSERT INTO test_suite_runs(id,project_id,execution_id,action,summary_json,created_at) VALUES (?,?,?,?,?,?)",
                (rid, project_id, execution_id, action, canonical_json(summary), _now()),
            )
        return rid

    def list_runs(self, project_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with db_session(self.db_path) as conn:
            if project_id:
                rows = conn.execute(
                    "SELECT * FROM test_suite_runs WHERE project_id=? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                    (project_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM test_suite_runs ORDER BY created_at DESC, rowid DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [
            {
                "id": r["id"],
                "project_id": r["project_id"],
                "execution_id": r["execution_id"],
                "action": r["action"],
                "summary": json.loads(r["summary_json"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    @staticmethod
    def _row(row: Any) -> dict[str, Any]:
        return {
            "spec_id": row["spec_id"],
            "project_id": row["project_id"],
            "profile_id": row["profile_id"],
            "generation": row["generation"],
            "kind": row["kind"],
            "schema_version": row["schema_version"],
            "status": row["status"],
            "fingerprint": row["fingerprint"],
            "spec": json.loads(row["spec_json"]),
            "oracle": json.loads(row["oracle_json"]),
            "provenance": json.loads(row["provenance_json"]),
            "validation_reasons": json.loads(row["validation_reasons_json"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
