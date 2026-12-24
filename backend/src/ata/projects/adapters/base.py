from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol


@dataclass
class DetectionResult:
    adapter_id: str
    detected: bool
    confidence: float
    reasons: list[str] = field(default_factory=list)


@dataclass
class ProjectProfile:
    adapter_id: str
    root_name: str
    frameworks: list[str] = field(default_factory=list)
    scripts: dict[str, str] = field(default_factory=dict)
    env_key_names: list[str] = field(default_factory=list)
    test_frameworks: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


class ProjectAdapter(Protocol):
    id: str

    def detect(self, root: Path) -> DetectionResult: ...
    def profile(self, root: Path) -> ProjectProfile: ...
