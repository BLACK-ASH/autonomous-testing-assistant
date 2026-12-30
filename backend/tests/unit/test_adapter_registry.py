from __future__ import annotations

from pathlib import Path

import pytest

from ata.projects.adapters.contract import (
    ADAPTER_CONTRACT_VERSION,
    AdapterMetadata,
    CapabilityNotSupportedError,
    DetectionResult,
    ProjectProfile,
)
from ata.projects.adapters.registry import AdapterManifest, AdapterRegistry, AdapterRegistryError


class _GoodAdapter:
    metadata = AdapterMetadata(
        adapter_id="good",
        name="Good",
        version="1.0.0",
        contract_version=ADAPTER_CONTRACT_VERSION,
        capabilities=("detect", "profile"),
    )

    @property
    def id(self) -> str:
        return self.metadata.adapter_id

    def capabilities(self):
        return self.metadata.capabilities

    def supports(self, capability: str) -> bool:
        return capability in self.metadata.capabilities

    def detect(self, root: Path) -> DetectionResult:
        return DetectionResult(adapter_id=self.id, detected=True, confidence=1.0, reasons=["ok"], capabilities=list(self.capabilities()), supported=True)

    def profile(self, root: Path) -> ProjectProfile:
        return ProjectProfile(adapter_id=self.id, root_name=root.name)


class _BadUndeclared:
    metadata = AdapterMetadata(adapter_id="bad", name="Bad", version="1.0.0", capabilities=("detect", "profile"))

    @property
    def id(self):
        return self.metadata.adapter_id

    def capabilities(self):
        return self.metadata.capabilities

    def supports(self, capability: str) -> bool:
        return capability in self.metadata.capabilities

    def detect(self, root: Path) -> DetectionResult:
        return DetectionResult(adapter_id=self.id, detected=True, confidence=1.0)

    def profile(self, root: Path) -> ProjectProfile:
        return ProjectProfile(adapter_id=self.id, root_name=root.name)

    def discover_tests(self, root: Path):  # undeclared capability
        return {"test_cases": []}


def test_manifest_rejects_unknown_contract_version() -> None:
    with pytest.raises(AdapterRegistryError, match="unsupported contract_version"):
        AdapterManifest.from_dict(
            {
                "adapter_id": "x",
                "name": "X",
                "version": "1.0.0",
                "contract_version": "9.9.9",
                "entrypoint": "ata.projects.adapters.mern:MernAdapter",
                "capabilities": ["detect", "profile"],
            }
        )


def test_manifest_rejects_unsafe_entrypoint() -> None:
    with pytest.raises(AdapterRegistryError, match="trusted"):
        AdapterManifest.from_dict(
            {
                "adapter_id": "x",
                "name": "X",
                "version": "1.0.0",
                "contract_version": ADAPTER_CONTRACT_VERSION,
                "entrypoint": "os:system",
                "capabilities": ["detect", "profile"],
            }
        )


def test_registry_rejects_undeclared_capability_method() -> None:
    reg = AdapterRegistry()
    with pytest.raises(AdapterRegistryError, match="undeclared capability method"):
        reg.register(_BadUndeclared())


def test_registry_rejects_duplicate_ids() -> None:
    reg = AdapterRegistry()
    reg.register(_GoodAdapter())
    with pytest.raises(AdapterRegistryError, match="duplicate"):
        reg.register(_GoodAdapter())


def test_load_manifest_file_validates_json(tmp_path: Path) -> None:
    p = tmp_path / "bad.json"
    p.write_text("{", encoding="utf-8")
    with pytest.raises(AdapterRegistryError, match="invalid manifest JSON"):
        AdapterManifest.load_json(p)


def test_capability_negotiation_blocks_unsupported_call() -> None:
    reg = AdapterRegistry()
    reg.register(_GoodAdapter())
    adapter = reg.get("good")
    assert adapter is not None
    assert adapter.supports("profile") is True
    assert adapter.supports("discover_surfaces") is False
    with pytest.raises(CapabilityNotSupportedError):
        reg.invoke("good", "discover_surfaces", Path("."))
    assert reg.invoke("good", "profile", Path(".")).adapter_id == "good"
