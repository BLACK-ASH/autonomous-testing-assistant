"""Project registry + analysis snapshot repository (stdlib sqlite)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from ata.core.db import db_session


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:16]}"


@dataclass
class Project:
    id: str
    name: str
    root_path: str
    adapter_id: str
    status: str
    config: dict[str, Any]
    created_at: str
    updated_at: str


class ProjectRepository:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    def create(self, *, name: str, root_path: str, adapter_id: str, config: dict[str, Any]) -> Project:
        now = _now()
        project = Project(
            id=_id("prj"),
            name=name,
            root_path=root_path,
            adapter_id=adapter_id,
            status="connected",
            config=config,
            created_at=now,
            updated_at=now,
        )
        with db_session(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO projects(id,name,root_path,adapter_id,status,config_json,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (
                    project.id,
                    project.name,
                    project.root_path,
                    project.adapter_id,
                    project.status,
                    _json(project.config),
                    project.created_at,
                    project.updated_at,
                ),
            )
        return project

    def list(self) -> list[Project]:
        with db_session(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM projects ORDER BY created_at DESC, id DESC"
            ).fetchall()
        return [self._row(r) for r in rows]

    def get(self, project_id: str) -> Project | None:
        with db_session(self.db_path) as conn:
            row = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        return self._row(row) if row else None

    def delete(self, project_id: str) -> bool:
        with db_session(self.db_path) as conn:
            cur = conn.execute("DELETE FROM projects WHERE id=?", (project_id,))
        return cur.rowcount > 0

    def save_analysis(self, *, project_id: str, adapter_id: str, analysis: dict[str, Any]) -> str:
        profile = analysis["profile"]
        summary = analysis["summary"]
        source_files = analysis["source_files"]
        symbols = analysis["symbols"]
        surfaces = analysis["surfaces"]
        test_cases = analysis["test_cases"]
        profile_id = _id("prf")
        now = _now()
        with db_session(self.db_path) as conn:
            conn.execute(
                "INSERT INTO project_profiles(id,project_id,adapter_id,created_at,profile_json,summary_json) VALUES (?,?,?,?,?,?)",
                (profile_id, project_id, adapter_id, now, _json(profile), _json(summary)),
            )
            for f in source_files:
                conn.execute(
                    """
                    INSERT INTO source_files(id,project_id,profile_id,rel_path,language,size_bytes,sha256,metadata_json)
                    VALUES (?,?,?,?,?,?,?,?)
                    """,
                    (
                        f["id"],
                        project_id,
                        profile_id,
                        f["rel_path"],
                        f["language"],
                        f.get("size_bytes", 0),
                        f.get("sha256", ""),
                        _json(f.get("metadata", {})),
                    ),
                )
            for s in symbols:
                conn.execute(
                    """
                    INSERT INTO symbols(id,project_id,profile_id,source_file_id,kind,name,start_line,end_line,signature,exported,metadata_json)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        s["id"],
                        project_id,
                        profile_id,
                        s["source_file_id"],
                        s["kind"],
                        s["name"],
                        s["start_line"],
                        s["end_line"],
                        s.get("signature", ""),
                        1 if s.get("exported") else 0,
                        _json(s.get("metadata", {})),
                    ),
                )
            for sf in surfaces:
                conn.execute(
                    """
                    INSERT INTO surfaces(id,project_id,profile_id,kind,method,path,name,source_file_id,symbol_id,metadata_json)
                    VALUES (?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        sf["id"],
                        project_id,
                        profile_id,
                        sf["kind"],
                        sf.get("method", ""),
                        sf.get("path", ""),
                        sf.get("name", ""),
                        sf.get("source_file_id"),
                        sf.get("symbol_id"),
                        _json(sf.get("metadata", {})),
                    ),
                )
            for tc in test_cases:
                conn.execute(
                    """
                    INSERT INTO test_cases(id,project_id,profile_id,source,kind,name,rel_path,framework,status,metadata_json)
                    VALUES (?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        tc["id"],
                        project_id,
                        profile_id,
                        tc.get("source", "existing"),
                        tc.get("kind", "project_test"),
                        tc["name"],
                        tc.get("rel_path", ""),
                        tc.get("framework", ""),
                        tc.get("status", "discovered"),
                        _json(tc.get("metadata", {})),
                    ),
                )
            conn.execute(
                "UPDATE projects SET updated_at=?, status='analyzed' WHERE id=?",
                (now, project_id),
            )
        return profile_id

    def latest_analysis(self, project_id: str) -> dict[str, Any] | None:
        with db_session(self.db_path) as conn:
            profile = conn.execute(
                "SELECT * FROM project_profiles WHERE project_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (project_id,),
            ).fetchone()
            if not profile:
                return None
            pid = profile["id"]
            source_files = conn.execute(
                "SELECT * FROM source_files WHERE profile_id=? ORDER BY rel_path", (pid,)
            ).fetchall()
            symbols = conn.execute(
                "SELECT * FROM symbols WHERE profile_id=? ORDER BY source_file_id, start_line", (pid,)
            ).fetchall()
            surfaces = conn.execute(
                "SELECT * FROM surfaces WHERE profile_id=? ORDER BY kind, path, name", (pid,)
            ).fetchall()
            test_cases = conn.execute(
                "SELECT * FROM test_cases WHERE profile_id=? ORDER BY rel_path, name", (pid,)
            ).fetchall()
        return {
            "profile_id": pid,
            "created_at": profile["created_at"],
            "summary": json.loads(profile["summary_json"]),
            "profile": json.loads(profile["profile_json"]),
            "source_files": [dict(r) | {"metadata": json.loads(r["metadata_json"])} for r in source_files],
            "symbols": [dict(r) | {"metadata": json.loads(r["metadata_json"]), "exported": bool(r["exported"])} for r in symbols],
            "surfaces": [dict(r) | {"metadata": json.loads(r["metadata_json"])} for r in surfaces],
            "test_cases": [dict(r) | {"metadata": json.loads(r["metadata_json"])} for r in test_cases],
        }

    @staticmethod
    def _row(row: Any) -> Project:
        return Project(
            id=row["id"],
            name=row["name"],
            root_path=row["root_path"],
            adapter_id=row["adapter_id"],
            status=row["status"],
            config=json.loads(row["config_json"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
