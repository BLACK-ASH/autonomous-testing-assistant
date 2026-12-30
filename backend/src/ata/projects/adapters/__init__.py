"""Adapter registry facade (Phase 7)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .contract import (
    ADAPTER_CONTRACT_VERSION,
    AdapterMetadata,
    CapabilityNotSupportedError,
    DetectionResult,
    ProjectAdapter,
    ProjectProfile,
    RuntimeBinding,
)
from .registry import AdapterManifest, AdapterRegistry, AdapterRegistryError, default_registry

_registry: AdapterRegistry | None = None


def get_registry() -> AdapterRegistry:
    global _registry
    if _registry is None:
        _registry = default_registry()
    return _registry


def reset_registry() -> None:
    global _registry
    _registry = None


def detect(root: Path) -> DetectionResult:
    return get_registry().detect(root)


def profile(root: Path, adapter_id: str | None = None) -> ProjectProfile:
    reg = get_registry()
    adapter = reg.get(adapter_id) if adapter_id else None
    if adapter is None:
        detection = reg.detect(root)
        adapter = reg.get(detection.adapter_id)
    if adapter is None:
        raise CapabilityNotSupportedError("none", "profile")
    if not adapter.supports("profile"):
        raise CapabilityNotSupportedError(adapter.id, "profile")
    return adapter.profile(root)


def supports(adapter_id: str) -> bool:
    return get_registry().supports(adapter_id)


def capabilities_for(adapter_id: str) -> list[str]:
    reg = get_registry()
    adapter = reg.get(adapter_id)
    return list(adapter.capabilities()) if adapter else []


def analyze(root_path: str, *, adapter_id: str | None = None) -> dict[str, Any]:
    return get_registry().analyze(root_path, adapter_id=adapter_id)


def list_adapters() -> list[dict[str, Any]]:
    items = []
    for adapter in get_registry().list():
        items.append(
            {
                **adapter.metadata.as_dict(),
                "supported": get_registry().supports(adapter.id),
            }
        )
    return items


__all__ = [
    "ADAPTER_CONTRACT_VERSION",
    "AdapterManifest",
    "AdapterMetadata",
    "AdapterRegistry",
    "AdapterRegistryError",
    "CapabilityNotSupportedError",
    "DetectionResult",
    "ProjectAdapter",
    "ProjectProfile",
    "RuntimeBinding",
    "analyze",
    "capabilities_for",
    "detect",
    "get_registry",
    "list_adapters",
    "profile",
    "reset_registry",
    "supports",
]
