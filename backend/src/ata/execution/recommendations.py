"""Rule-based test recommendations from SurfaceMap and TestInventory.

Rationale describes only what is observed in the analysis snapshot; no claims
about coverage, correctness, or defect detection are made.
"""

from __future__ import annotations

import hashlib
from typing import Any

MAX_RECOMMENDATIONS = 100


def _rec_id(kind: str, target_key: str) -> str:
    digest = hashlib.sha256(f"{kind}|{target_key}".encode()).hexdigest()[:16]
    return f"rec_{digest}"


def recommend_tests(analysis: dict[str, Any]) -> list[dict[str, Any]]:
    surfaces = analysis.get("surfaces") or []
    test_cases = analysis.get("test_cases") or []
    by_key: dict[tuple[str, str], dict[str, Any]] = {}

    for s in surfaces:
        kind = str(s.get("kind", ""))
        method = str(s.get("method", "")).upper()
        path = str(s.get("path", ""))
        name = str(s.get("name", ""))
        sid = str(s.get("id", ""))
        if kind == "api_endpoint" and method in {"GET", "POST", "PUT", "PATCH", "DELETE"} and path:
            key = ("api_probe", f"{method} {path}")
            rec = by_key.setdefault(
                key,
                {
                    "id": _rec_id(*key),
                    "test_id": _rec_id(*key),
                    "kind": "api_probe",
                    "source": "surface_map",
                    "name": f"API {method} {path}",
                    "target": {"method": method, "path": path},
                    "rationale": (
                        f"SurfaceMap lists an Express {method} {path} endpoint"
                        + (f" handled by {name}" if name and name != "handler" else "")
                        + "; an isolated loopback probe can record its status, headers, and redacted response metadata."
                    ),
                    "priority": 1,
                    "surface_ids": [],
                    "test_case_ids": [],
                },
            )
            if sid and sid not in rec["surface_ids"]:
                rec["surface_ids"].append(sid)
        elif kind == "route" and path:
            key = ("browser_flow", path)
            rec = by_key.setdefault(
                key,
                {
                    "id": _rec_id(*key),
                    "test_id": _rec_id(*key),
                    "kind": "browser_flow",
                    "source": "surface_map",
                    "name": f"Browser GET {path}",
                    "target": {"path": path, "method": "GET"},
                    "rationale": (
                        f"SurfaceMap lists a React route {path}; loading it in headless Chromium "
                        "can capture console errors, page errors, and network events."
                    ),
                    "priority": 2,
                    "surface_ids": [],
                    "test_case_ids": [],
                },
            )
            if sid and sid not in rec["surface_ids"]:
                rec["surface_ids"].append(sid)

    for tc in test_cases:
        rel = str(tc.get("rel_path", ""))
        tid = str(tc.get("id", ""))
        name = str(tc.get("name", ""))
        framework = str(tc.get("framework", "") or "unknown")
        if not rel:
            continue
        key = ("project_test", rel)
        rec = by_key.setdefault(
            key,
            {
                "id": _rec_id(*key),
                "test_id": _rec_id(*key),
                "kind": "project_test",
                "source": "test_inventory",
                "name": f"Existing test: {name or rel}",
                "target": {"rel_path": rel},
                "rationale": (
                    f"TestInventory discovered {name or rel} at {rel} (framework {framework}); "
                    "running the declared project test command can capture stdout, stderr, and exit status."
                ),
                "priority": 3,
                "surface_ids": [],
                "test_case_ids": [],
            },
        )
        if tid and tid not in rec["test_case_ids"]:
            rec["test_case_ids"].append(tid)

    return sorted(by_key.values(), key=lambda r: (r["priority"], r["name"]))[:MAX_RECOMMENDATIONS]
