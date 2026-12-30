"""Minimal Python adapter (Phase 7): detection + capability reporting only."""

from __future__ import annotations

import configparser
from pathlib import Path
from typing import Any

from .contract import AdapterMetadata, DetectionResult, ProjectProfile

_PY_MARKERS = ("pyproject.toml", "requirements.txt", "setup.py", "setup.cfg", "Pipfile")
_TEST_MARKERS = ("pytest.ini", "tox.ini", "conftest.py")


class PythonAdapter:
    metadata = AdapterMetadata(
        adapter_id="python",
        name="Python (minimal)",
        version="0.1.0",
        description="Detects Python projects and reports limited capabilities (no execution support yet).",
        supported_runtimes=("python",),
        capabilities=("detect", "profile"),
        runtime_bindings=(),
    )

    @property
    def id(self) -> str:
        return self.metadata.adapter_id

    def capabilities(self) -> tuple[str, ...]:
        return self.metadata.capabilities

    def supports(self, capability: str) -> bool:
        return capability in self.metadata.capabilities

    def detect(self, root: Path) -> DetectionResult:
        reasons: list[str] = []
        score = 0.0
        for name in _PY_MARKERS:
            if (root / name).exists():
                score += 0.35
                reasons.append(f"{name} found")
        for name in _TEST_MARKERS:
            if (root / name).exists():
                score += 0.1
                reasons.append(f"{name} found")
        py_files = list(root.glob("*.py"))[:3]
        if py_files:
            score += 0.15
            reasons.append("python source files found")
        detected = score >= 0.35
        if not detected:
            reasons.append("No Python project signals found.")
        return DetectionResult(
            adapter_id=self.id,
            detected=detected,
            confidence=min(score, 1.0),
            reasons=reasons,
            capabilities=list(self.capabilities()),
            supported=detected,
            unsupported_reason=None if detected else "Project does not look like a supported Python project.",
        )

    def profile(self, root: Path) -> ProjectProfile:
        frameworks: list[str] = []
        test_frameworks: list[str] = []
        scripts: dict[str, str] = {}
        env_key_names: list[str] = []
        metadata: dict[str, Any] = {
            "has_pyproject": (root / "pyproject.toml").exists(),
            "has_requirements": (root / "requirements.txt").exists(),
            "support_level": "detection_only",
        }
        pyproject = root / "pyproject.toml"
        if pyproject.exists():
            try:
                text = pyproject.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                text = ""
            lowered = text.lower()
            for fw in ("fastapi", "django", "flask"):
                if fw in lowered:
                    frameworks.append(fw)
            if "pytest" in lowered:
                test_frameworks.append("pytest")
        req = root / "requirements.txt"
        if req.exists():
            try:
                for raw in req.read_text(encoding="utf-8", errors="ignore").splitlines():
                    name = raw.strip().lower().split("==")[0].split(">=")[0].split("<=")[0]
                    if name in {"fastapi", "django", "flask"} and name not in frameworks:
                        frameworks.append(name)
                    if name == "pytest" and "pytest" not in test_frameworks:
                        test_frameworks.append("pytest")
            except OSError:
                pass
        if ((root / "pytest.ini").exists() or (root / "conftest.py").exists()) and "pytest" not in test_frameworks:
            test_frameworks.append("pytest")
        setup_cfg = root / "setup.cfg"
        if setup_cfg.exists():
            parser = configparser.ConfigParser()
            try:
                parser.read_string(setup_cfg.read_text(encoding="utf-8", errors="ignore"))
                if parser.has_option("tool:pytest", "testpaths") and "pytest" not in test_frameworks:
                    test_frameworks.append("pytest")
            except (OSError, configparser.Error, ValueError):
                pass
        return ProjectProfile(
            adapter_id=self.id,
            root_name=root.name,
            frameworks=sorted(frameworks),
            scripts=scripts,
            env_key_names=env_key_names,
            test_frameworks=sorted(test_frameworks),
            metadata=metadata,
        )
