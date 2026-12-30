from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any
from uuid import uuid4

from ata.projects.adapters.contract import CapabilityNotSupportedError, ProjectAdapter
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


def discover_tests_for_root(root: Path, test_frameworks: list[str]) -> list[dict[str, Any]]:
    index = index_project(root)
    source_files = [{"rel_path": f.rel_path, "language": f.language} for f in index.files]
    return _discover_tests(source_files, test_frameworks)


def analyze_project(root_path: str, *, adapter: ProjectAdapter) -> dict[str, Any]:
    root = validate_project_root(root_path)
    if not adapter.supports("detect") or not adapter.supports("profile"):
        raise CapabilityNotSupportedError(adapter.id, "detect/profile")

    detection = adapter.detect(root)
    profile = adapter.profile(root)
    capabilities = list(adapter.capabilities())
    supported = bool(detection.detected and adapter.supports("detect") and adapter.supports("profile"))

    source_files: list[dict[str, Any]] = []
    symbols: list[dict[str, Any]] = []
    surfaces: list[dict[str, Any]] = []
    test_cases: list[dict[str, Any]] = []
    index_stats: dict[str, Any] = {"file_count": 0, "symbol_count": 0, "surface_count": 0, "api_endpoint_count": 0}

    if supported and adapter.supports("discover_surfaces"):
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
        index_stats = index.stats
        if adapter.supports("discover_tests"):
            test_cases = _discover_tests(source_files, profile.test_frameworks)

    summary = {
        **index_stats,
        "test_case_count": len(test_cases),
        "frameworks": profile.frameworks,
        "test_frameworks": profile.test_frameworks,
        "env_key_count": len(profile.env_key_names),
        "script_count": len(profile.scripts),
        "detection_confidence": detection.confidence,
        "capabilities": capabilities,
        "supported": supported,
    }
    profile_payload = asdict(profile)
    profile_payload["detection"] = asdict(detection)
    profile_payload["capabilities"] = capabilities
    profile_payload["supported"] = supported
    profile_payload["unsupported_reason"] = detection.unsupported_reason
    # never include env values, only names
    profile_payload["env_key_names"] = profile.env_key_names

    return {
        "adapter_id": adapter.id,
        "root": str(root),
        "profile": profile_payload,
        "summary": summary,
        "source_files": source_files,
        "symbols": symbols,
        "surfaces": surfaces,
        "test_cases": test_cases,
        "capabilities": capabilities,
        "supported": supported,
        "unsupported_reason": detection.unsupported_reason,
    }
