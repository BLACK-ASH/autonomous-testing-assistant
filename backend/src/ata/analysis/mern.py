from __future__ import annotations

from dataclasses import asdict
from typing import Any
from uuid import uuid4

from ata.projects.adapters.mern import MernAdapter
from ata.projects.paths import validate_project_root

from .source_index import index_project

_TEST_FILE_MARKERS = (".test.", ".spec.", "_test.", "_spec.")
_TEST_DIRS = {"__tests__", "tests", "test", "e2e", "cypress"}


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:16]}"


def _discover_tests(files: list[dict[str, Any]], test_frameworks: list[str]) -> list[dict[str, Any]]:
    tests: list[dict[str, Any]] = []
    frameworks = test_frameworks or ["unknown"]
    for f in files:
        rel = f["rel_path"]
        lower = rel.lower()
        parts = set(lower.replace("\\", "/").split("/"))
        is_test = any(m in lower for m in _TEST_FILE_MARKERS) or bool(parts & _TEST_DIRS)
        if not is_test:
            continue
        framework = frameworks[0] if len(frameworks) == 1 else "mixed"
        for fw in frameworks:
            if fw in lower:
                framework = fw
                break
        tests.append(
            {
                "id": _new_id("tst"),
                "source": "existing",
                "kind": "project_test",
                "name": rel.rsplit("/", 1)[-1],
                "rel_path": rel,
                "framework": framework,
                "status": "discovered",
                "metadata": {"language": f.get("language")},
            }
        )
    return tests


def analyze_mern_project(root_path: str) -> dict[str, Any]:
    root = validate_project_root(root_path)
    adapter = MernAdapter()
    detection = adapter.detect(root)
    profile = adapter.profile(root)
    index = index_project(root)

    source_files = [
        {
            "id": f.id,
            "rel_path": f.rel_path,
            "language": f.language,
            "size_bytes": f.size_bytes,
            "sha256": f.sha256,
            "metadata": f.metadata,
        }
        for f in index.files
    ]
    symbols = [
        {
            "id": s.id,
            "source_file_id": s.source_file_id,
            "kind": s.kind,
            "name": s.name,
            "start_line": s.start_line,
            "end_line": s.end_line,
            "signature": s.signature,
            "exported": s.exported,
            "metadata": s.metadata,
        }
        for s in index.symbols
    ]
    surfaces = [
        {
            "id": s.id,
            "kind": s.kind,
            "method": s.method,
            "path": s.path,
            "name": s.name,
            "source_file_id": s.source_file_id,
            "symbol_id": s.symbol_id,
            "metadata": s.metadata,
        }
        for s in index.surfaces
    ]
    test_cases = _discover_tests(source_files, profile.test_frameworks)

    summary = {
        **index.stats,
        "test_case_count": len(test_cases),
        "frameworks": profile.frameworks,
        "test_frameworks": profile.test_frameworks,
        "env_key_count": len(profile.env_key_names),
        "script_count": len(profile.scripts),
        "detection_confidence": detection.confidence,
    }
    profile_payload = asdict(profile)
    profile_payload["detection"] = asdict(detection)
    # never include env values, only names
    profile_payload["env_key_names"] = profile.env_key_names

    return {
        "adapter_id": "mern",
        "root": str(root),
        "profile": profile_payload,
        "summary": summary,
        "source_files": source_files,
        "symbols": symbols,
        "surfaces": surfaces,
        "test_cases": test_cases,
    }
