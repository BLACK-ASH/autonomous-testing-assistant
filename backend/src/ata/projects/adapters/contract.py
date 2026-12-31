"""Versioned adapter contract (Phase 7).

Adapters are validated, in-process implementations of this contract. Manifests may
reference only built-in/trusted entry points; no arbitrary filesystem code execution.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

ADAPTER_CONTRACT_VERSION = "1.0.0"
SUPPORTED_CONTRACT_VERSIONS = frozenset({ADAPTER_CONTRACT_VERSION})

CapabilityName = Literal[
    "detect",
    "profile",
    "discover_surfaces",
    "discover_tests",
    "run_command",
    "collect_backend_signals",
    "monitor",
]

ALL_CAPABILITIES: tuple[CapabilityName, ...] = (
    "detect",
    "profile",
    "discover_surfaces",
    "discover_tests",
    "run_command",
    "collect_backend_signals",
    "monitor",
)

# Capabilities required for a project to be considered supported by ATA analysis.
MIN_SUPPORTED_CAPABILITIES = frozenset({"detect", "profile"})


@dataclass(frozen=True)
class RuntimeBinding:
    """Explicit, validated runtime mount exposed to the sandbox."""

    name: str
    host_path: str
    sandbox_path: str
    mode: Literal["ro"] = "ro"

    def as_dict(self) -> dict[str, str]:
        return {
            "name": self.name,
            "host_path": self.host_path,
            "sandbox_path": self.sandbox_path,
            "mode": self.mode,
        }


@dataclass(frozen=True)
class AdapterMetadata:
    adapter_id: str
    name: str
    version: str
    contract_version: str = ADAPTER_CONTRACT_VERSION
    description: str = ""
    supported_runtimes: tuple[str, ...] = ()
    capabilities: tuple[CapabilityName, ...] = ()
    runtime_bindings: tuple[RuntimeBinding, ...] = ()
    start_command: tuple[str, ...] = ()
    signal_sources: tuple[str, ...] = ()
    coverage_hook: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "adapter_id": self.adapter_id,
            "name": self.name,
            "version": self.version,
            "contract_version": self.contract_version,
            "description": self.description,
            "supported_runtimes": list(self.supported_runtimes),
            "capabilities": list(self.capabilities),
            "runtime_bindings": [b.as_dict() for b in self.runtime_bindings],
            "start_command": list(self.start_command),
            "signal_sources": list(self.signal_sources),
            "coverage_hook": list(self.coverage_hook),
        }


@dataclass
class DetectionResult:
    adapter_id: str
    detected: bool
    confidence: float
    reasons: list[str] = field(default_factory=list)
    capabilities: list[str] = field(default_factory=list)
    supported: bool = False
    unsupported_reason: str | None = None


@dataclass
class ProjectProfile:
    adapter_id: str
    root_name: str
    frameworks: list[str] = field(default_factory=list)
    scripts: dict[str, str] = field(default_factory=dict)
    env_key_names: list[str] = field(default_factory=list)
    test_frameworks: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


class CapabilityNotSupportedError(RuntimeError):
    def __init__(self, adapter_id: str, capability: str):
        super().__init__(f"Adapter '{adapter_id}' does not support capability '{capability}'")
        self.adapter_id = adapter_id
        self.capability = capability


@runtime_checkable
class ProjectAdapter(Protocol):
    metadata: AdapterMetadata

    @property
    def id(self) -> str: ...

    def capabilities(self) -> tuple[CapabilityName, ...]: ...

    def supports(self, capability: str) -> bool: ...

    def detect(self, root: Path) -> DetectionResult: ...

    def profile(self, root: Path) -> ProjectProfile: ...
