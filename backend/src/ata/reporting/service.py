"""Phase 4: report generation, persistence, and safe retrieval."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ata.core.db.connection import connect
from ata.core.logging.redaction import redact_event_dict

from .bundles import FORMATS, ExportError, build_bundle, render

_SAFE_REL_RE = re.compile(r"^[A-Za-z0-9_.-]+/reports/[A-Za-z0-9_-]{1,64}\.(json|html|csv)$")
_MEDIA_TYPES = {"json": "application/json; charset=utf-8", "html": "text/html; charset=utf-8", "csv": "text/csv; charset=utf-8"}


class ReportService:
    def __init__(self, db_path: Path, runs_dir: Path):
        self.db_path = db_path
        self.runs_dir = runs_dir

    def export(
        self,
        execution_id: str,
        formats: list[str],
        *,
        extra_redaction_keys: tuple[str, ...] | list[str] = (),
        max_export_bytes: int = 10_000_000,
    ) -> list[dict[str, Any]]:
        if not formats or any(f not in FORMATS for f in formats):
            raise ExportError("formats must be a non-empty subset of json, html, csv")
        bundle = build_bundle(
            self.db_path, self.runs_dir, execution_id,
            extra_redaction_keys=extra_redaction_keys,
            max_export_bytes=max_export_bytes,
        )
        out_dir = self.runs_dir / execution_id / "reports"
        out_dir.mkdir(parents=True, exist_ok=True)
        if not out_dir.resolve().is_relative_to(self.runs_dir.resolve()):
            raise ExportError("report directory escapes runs_dir")
        created_at = datetime.now(UTC).isoformat()
        metadata = {
            "bundle_id": bundle["bundle_id"],
            "redacted": True,
            "missing_evidence": bundle["missing_evidence"],
            "ata_version": bundle["ata_version"],
        }
        results: list[dict[str, Any]] = []
        conn = connect(self.db_path)
        try:
            project_id = conn.execute("SELECT project_id FROM executions WHERE id = ?", (execution_id,)).fetchone()["project_id"]
            for fmt in sorted(set(formats)):
                content = render(fmt, bundle)
                if len(content) > max_export_bytes:
                    raise ExportError("rendered report exceeds configured export size limit")
                rel = f"{execution_id}/reports/{bundle['bundle_id']}.{fmt}"
                target = self.runs_dir / rel
                if target.is_symlink():
                    raise ExportError("refusing to write through symlink")
                target.write_bytes(content)
                report_id = f"rpt_{bundle['bundle_id']}_{fmt}"
                conn.execute(
                    "INSERT OR REPLACE INTO reports(id,execution_id,project_id,kind,format,path,size_bytes,sha256,created_at,metadata_json) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (report_id, execution_id, project_id, "evidence_bundle", fmt, rel, len(content),
                     hashlib.sha256(content).hexdigest(), created_at,
                     json.dumps(metadata, sort_keys=True, ensure_ascii=False)),
                )
                results.append(
                    {
                        "id": report_id,
                        "execution_id": execution_id,
                        "format": fmt,
                        "size_bytes": len(content),
                        "sha256": hashlib.sha256(content).hexdigest(),
                        "created_at": created_at,
                        "download_url": f"/api/reports/{report_id}/download",
                        "media_type": _MEDIA_TYPES[fmt],
                        "metadata": redact_event_dict(metadata),
                    }
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return results

    def list_reports(self, execution_id: str | None = None) -> list[dict[str, Any]]:
        conn = connect(self.db_path)
        try:
            if execution_id:
                rows = conn.execute(
                    "SELECT id, execution_id, project_id, kind, format, size_bytes, sha256, created_at "
                    "FROM reports WHERE execution_id = ? ORDER BY created_at DESC, id DESC",
                    (execution_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, execution_id, project_id, kind, format, size_bytes, sha256, created_at "
                    "FROM reports ORDER BY created_at DESC, id DESC LIMIT 200"
                ).fetchall()
            return [
                {
                    **{k: r[k] for k in ("id", "execution_id", "project_id", "kind", "format", "size_bytes", "sha256", "created_at")},
                    "download_url": f"/api/reports/{r['id']}/download",
                }
                for r in rows
            ]
        finally:
            conn.close()

    def resolve_report(self, report_id: str) -> Path:
        conn = connect(self.db_path)
        try:
            row = conn.execute("SELECT path, format FROM reports WHERE id = ?", (report_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise LookupError("report not found")
        rel = str(row["path"])
        if not _SAFE_REL_RE.fullmatch(rel):
            raise ExportError("unsafe report path in database")
        root = self.runs_dir.resolve()
        target = (root / rel).resolve()
        if not target.is_relative_to(root) or target.is_symlink() or not target.is_file():
            raise ExportError("report path escapes approved reports directory or is unavailable")
        return target
