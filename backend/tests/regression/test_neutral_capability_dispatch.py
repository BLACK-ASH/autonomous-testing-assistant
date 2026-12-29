"""Phase 6: generic paths resolve adapter capability without hardcoding a stack."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from ata.api.app import create_app
from ata.core.logging.logger import reset_logging
from ata.projects import adapters

REPO_ROOT = Path(__file__).resolve().parents[3]
_HARDCODED_ADAPTER = re.compile(r"""(?:adapter_id["']?\s*[:=]\s*["']mern["']|DEFAULT\s+['"]mern['"])""")


def test_generic_paths_do_not_hardcode_adapter_id() -> None:
    generic_dirs = [
        REPO_ROOT / "backend/src/ata/core",
        REPO_ROOT / "backend/src/ata/api",
        REPO_ROOT / "backend/src/ata/evaluation",
        REPO_ROOT / "dashboard/src",
    ]
    hits = [
        f"{path.relative_to(REPO_ROOT)}:{line_no}"
        for directory in generic_dirs
        for path in directory.rglob("*")
        if path.is_file() and path.suffix in {".py", ".ts", ".tsx"}
        for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if _HARDCODED_ADAPTER.search(line)
    ]
    assert hits == []


def test_create_project_resolves_adapter_from_capability_and_analyzes(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "demo"
    root.mkdir()
    (root / "package.json").write_text('{"name": "demo", "dependencies": {"express": "^4.0.0"}}', encoding="utf-8")
    monkeypatch.setenv("ATA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATA_ALLOWED_PROJECT_ROOTS", str(tmp_path))
    reset_logging()
    with TestClient(create_app()) as client:
        created = client.post("/api/projects", json={"name": "demo", "root_path": str(root)})
        assert created.status_code == 200, created.text
        project = created.json()["project"]
        assert project["adapter_id"] == adapters.detect(root).adapter_id

        analyzed = client.post(f"/api/projects/{project['id']}/analyze")
        assert analyzed.status_code == 200, analyzed.text
        assert analyzed.json()["analysis"]["profile"]["adapter_id"] == project["adapter_id"]


def test_create_project_rejects_unsupported_adapter_without_hardcoded_message(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ATA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATA_ALLOWED_PROJECT_ROOTS", str(tmp_path))
    reset_logging()
    with TestClient(create_app()) as client:
        res = client.post("/api/projects", json={"root_path": str(tmp_path), "adapter_id": "unsupported_stack"})
        assert res.status_code == 400
        assert "unsupported_stack" in res.json()["detail"]


def test_explicit_builtin_adapter_keeps_demo_compatible(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ATA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATA_ALLOWED_PROJECT_ROOTS", str(tmp_path))
    reset_logging()
    with TestClient(create_app()) as client:
        adapter_id = adapters.detect(tmp_path).adapter_id
        res = client.post("/api/projects", json={"root_path": str(tmp_path), "adapter_id": adapter_id})
        assert res.status_code == 200, res.text
        assert res.json()["project"]["adapter_id"] == adapter_id
