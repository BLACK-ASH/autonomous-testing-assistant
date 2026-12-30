"""Map normalized evidence frames/HTTP hints to SourceIndex symbols (read-only)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ata.core.db import db_session


def _norm_path(value: str | None) -> str:
    if not value:
        return ""
    s = value.replace("\\", "/").strip()
    # browser stack frames carry loopback origins (http://127.0.0.1:PORT/app.js)
    s = re.sub(r"^https?://[^/]+/", "", s)
    # common sandbox prefixes (repeat for file:///tmp/ata-workspace/... forms)
    changed = True
    while changed:
        before = s
        for prefix in ("file://", "/tmp/ata-workspace/"):
            s = s.removeprefix(prefix)
        changed = s != before
    while s.startswith("./"):
        s = s[2:]
    # drop obvious workspace absolute prefix remnants
    if "/workspace/" in s:
        s = s.split("/workspace/", 1)[1]
    return s


def _path_match(frame_file: str, rel_path: str) -> int:
    """Higher is better. 0 means no match."""
    f = _norm_path(frame_file)
    r = _norm_path(rel_path)
    if not f or not r:
        return 0
    if f == r:
        return 100
    if f.endswith("/" + r) or r.endswith("/" + f):
        return 80
    if f.endswith(r) or r.endswith(f):
        return 60
    # basename fallback only when unique-ish caller checks later
    if Path(f).name == Path(r).name:
        return 30
    return 0


def load_analysis_snapshot(db_path: Path, project_id: str, profile_id: str | None = None, conn: Any | None = None) -> dict[str, Any] | None:
    def _load(c: Any) -> dict[str, Any] | None:
        if profile_id:
            profile = c.execute(
                "SELECT * FROM project_profiles WHERE id=? AND project_id=?",
                (profile_id, project_id),
            ).fetchone()
        else:
            profile = c.execute(
                "SELECT * FROM project_profiles WHERE project_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (project_id,),
            ).fetchone()
        if not profile:
            return None
        pid = profile["id"]
        source_files = [dict(r) | {"metadata": json.loads(r["metadata_json"] or "{}")} for r in c.execute(
            "SELECT * FROM source_files WHERE profile_id=? ORDER BY rel_path", (pid,)
        ).fetchall()]
        symbols = [dict(r) | {"metadata": json.loads(r["metadata_json"] or "{}"), "exported": bool(r["exported"])} for r in c.execute(
            "SELECT * FROM symbols WHERE profile_id=? ORDER BY source_file_id, start_line", (pid,)
        ).fetchall()]
        surfaces = [dict(r) | {"metadata": json.loads(r["metadata_json"] or "{}")} for r in c.execute(
            "SELECT * FROM surfaces WHERE profile_id=? ORDER BY kind, path, name", (pid,)
        ).fetchall()]
        return {
            "profile_id": pid,
            "source_files": source_files,
            "symbols": symbols,
            "surfaces": surfaces,
            "files_by_id": {f["id"]: f for f in source_files},
            "symbols_by_id": {s["id"]: s for s in symbols},
        }

    if conn is not None:
        return _load(conn)
    with db_session(db_path) as c:
        return _load(c)


def map_frame_to_source(frame: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
    """Return mapping result with explicit status: mapped|ambiguous|unresolved."""
    frame_file = str(frame.get("file") or "")
    line = frame.get("line")
    line_i = int(line) if isinstance(line, int) or (isinstance(line, str) and str(line).isdigit()) else None
    candidates: list[dict[str, Any]] = []
    for sf in snapshot.get("source_files", []):
        score = _path_match(frame_file, sf["rel_path"])
        if score <= 0:
            continue
        candidates.append({"source_file": sf, "path_score": score})
    if not candidates:
        return {"status": "unresolved", "reason": "no_matching_source_file", "frame": frame}
    best_path = max(c["path_score"] for c in candidates)
    top_files = [c for c in candidates if c["path_score"] == best_path]
    if len(top_files) > 1:
        reason = "multiple_basename_matches" if best_path == 30 else "multiple_path_matches"
        return {"status": "ambiguous", "reason": reason, "frame": frame, "candidates": [c["source_file"]["rel_path"] for c in top_files[:5]]}
    source_file = top_files[0]["source_file"]
    symbols = [s for s in snapshot.get("symbols", []) if s["source_file_id"] == source_file["id"]]
    symbol = _nearest_symbol(symbols, line_i)
    result = {
        "status": "mapped",
        "frame": frame,
        "source_file_id": source_file["id"],
        "file_path": source_file["rel_path"],
        "line": line_i,
        "symbol_id": symbol["id"] if symbol else None,
        "symbol_name": symbol["name"] if symbol else None,
        "symbol_kind": symbol["kind"] if symbol else None,
        "line_start": symbol["start_line"] if symbol else line_i,
        "line_end": symbol["end_line"] if symbol else line_i,
        "confidence": "high" if best_path >= 80 and symbol else ("medium" if best_path >= 60 or symbol else "low"),
        "resolution": "file+line+symbol" if symbol and line_i is not None else ("file+symbol" if symbol else "file_only"),
    }
    # ambiguous if multiple symbols enclose same line equally (rare nested same span)
    if symbol and line_i is not None:
        enclosing = [s for s in symbols if s["start_line"] <= line_i <= s["end_line"]]
        spans = sorted({(s["end_line"] - s["start_line"], s["start_line"]) for s in enclosing})
        if len(enclosing) > 1 and len(spans) > 1 and spans[0] == spans[1]:
            result["status"] = "ambiguous"
            result["reason"] = "multiple_enclosing_symbols"
            result["candidates"] = [s["name"] for s in enclosing[:5]]
    return result


def _nearest_symbol(symbols: list[dict[str, Any]], line: int | None) -> dict[str, Any] | None:
    if not symbols:
        return None
    if line is None:
        # stable fallback: prefer non-variable top-level symbol
        ranked = sorted(symbols, key=lambda s: (0 if s["kind"] != "variable" else 1, s["start_line"], s["id"]))
        return ranked[0]
    enclosing = [s for s in symbols if int(s["start_line"]) <= line <= int(s["end_line"])]
    if enclosing:
        # smallest span, then deepest start
        enclosing.sort(key=lambda s: ((int(s["end_line"]) - int(s["start_line"])), -int(s["start_line"]), s["id"]))
        return enclosing[0]
    # nearest by distance to start
    by_dist = sorted(symbols, key=lambda s: (min(abs(line - int(s["start_line"])), abs(line - int(s["end_line"]))), s["start_line"], s["id"]))
    nearest = by_dist[0]
    dist = min(abs(line - int(nearest["start_line"])), abs(line - int(nearest["end_line"])))
    return nearest if dist <= 5 else None


def map_http_to_surface(method: str | None, path: str | None, snapshot: dict[str, Any]) -> dict[str, Any]:
    method_u = (method or "").upper()
    req_path = _normalize_route_path(path)
    if not req_path:
        return {"status": "unresolved", "reason": "missing_path"}
    best: dict[str, Any] | None = None
    best_score = -1
    for sf in snapshot.get("surfaces", []):
        if sf.get("kind") != "api_endpoint":
            continue
        s_method = (sf.get("method") or "").upper()
        if method_u and s_method not in {method_u, "ALL", "USE"}:
            continue
        score = _route_score(req_path, str(sf.get("path") or ""))
        if s_method == method_u:
            score += 10
        if score > best_score:
            best_score = score
            best = sf
    if not best or best_score < 40:
        return {"status": "unresolved", "reason": "no_matching_surface", "method": method_u, "path": req_path}
    symbol = snapshot.get("symbols_by_id", {}).get(best.get("symbol_id"))
    source_file = snapshot.get("files_by_id", {}).get(best.get("source_file_id"))
    return {
        "status": "mapped",
        "surface_id": best["id"],
        "method": best.get("method"),
        "route_path": best.get("path"),
        "file_path": (source_file or {}).get("rel_path"),
        "source_file_id": best.get("source_file_id"),
        "symbol_id": best.get("symbol_id"),
        "symbol_name": best.get("name") or (symbol or {}).get("name"),
        "line_start": (symbol or {}).get("start_line"),
        "line_end": (symbol or {}).get("end_line"),
        "confidence": "high" if best_score >= 100 else "medium",
        "score": best_score,
    }


def _normalize_route_path(path: str | None) -> str:
    if not path:
        return ""
    p = path.split("?", 1)[0].strip()
    if not p.startswith("/"):
        p = "/" + p
    if len(p) > 1 and p.endswith("/"):
        p = p[:-1]
    return p


def _route_score(req_path: str, surface_path: str) -> int:
    s = _normalize_route_path(surface_path)
    if not s:
        return 0
    if req_path == s:
        return 100
    # express params / prefix handling
    s_parts = [p for p in s.split("/") if p]
    r_parts = [p for p in req_path.split("/") if p]
    if not s_parts:
        return 10 if not r_parts else 0
    if len(s_parts) > len(r_parts):
        return 0
    score = 40
    for sp, rp in zip(s_parts, r_parts):
        if sp.startswith(":") or sp in {"*", "(middleware)"}:
            score += 5
        elif sp == rp:
            score += 15
        else:
            return 0
    if len(s_parts) == len(r_parts):
        score += 20
    return score
