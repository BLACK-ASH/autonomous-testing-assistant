from __future__ import annotations

from pathlib import Path

import pytest

from ata.projects.paths import PathPolicyError, validate_project_root


def _settings(tmp_path: Path, root: Path):
    from ata.core.config import Settings
    return Settings(data_dir=tmp_path / "data", allowed_project_roots=[str(root)])


def test_rejects_outside_allowed_root(tmp_path, monkeypatch):
    root = tmp_path / "allowed"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setattr("ata.projects.paths.get_settings", lambda: _settings(tmp_path, root))
    with pytest.raises(PathPolicyError):
        validate_project_root(str(outside))


def test_rejects_traversal_escape(tmp_path, monkeypatch):
    root = tmp_path / "allowed"
    root.mkdir()
    (root / "proj").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setattr("ata.projects.paths.get_settings", lambda: _settings(tmp_path, root))
    with pytest.raises(PathPolicyError):
        validate_project_root(str(root / "proj" / ".." / ".." / "outside"))


def test_accepts_valid_project_dir(tmp_path, monkeypatch):
    root = tmp_path / "allowed"
    proj = root / "proj"
    proj.mkdir(parents=True)
    monkeypatch.setattr("ata.projects.paths.get_settings", lambda: _settings(tmp_path, root))
    resolved = validate_project_root(str(proj))
    assert resolved == proj.resolve()


def test_rejects_missing_path(tmp_path, monkeypatch):
    root = tmp_path / "allowed"
    root.mkdir()
    monkeypatch.setattr("ata.projects.paths.get_settings", lambda: _settings(tmp_path, root))
    with pytest.raises(PathPolicyError):
        validate_project_root(str(root / "nope"))
