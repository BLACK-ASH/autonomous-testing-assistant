from __future__ import annotations

from pathlib import Path

from ata.projects.adapters.python_adapter import PythonAdapter


def test_python_adapter_detects_and_profiles_minimal_project(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nname="demo"\ndependencies=["fastapi"]\n', encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("pytest\nfastapi\n", encoding="utf-8")
    adapter = PythonAdapter()
    det = adapter.detect(tmp_path)
    profile = adapter.profile(tmp_path)

    assert det.detected is True
    assert det.adapter_id == "python"
    assert det.supported is True
    assert "detect" in det.capabilities
    assert "profile" in det.capabilities
    assert "fastapi" in profile.frameworks
    assert "pytest" in profile.test_frameworks
    assert adapter.supports("run_command") is False
