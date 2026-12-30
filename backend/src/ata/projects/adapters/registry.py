"""Validated adapter registry and discovery.

Safety: manifests are data only. The only executable entry points allowed are
trusted built-in adapter classes inside the ``ata.projects.adapters`` package.
"""

from __future__ import annotations

import importlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .contract import (
    ALL_CAPABILITIES,
    MIN_SUPPORTED_CAPABILITIES,
    SUPPORTED_CONTRACT_VERSIONS,
    AdapterMetadata,
    CapabilityName,
    CapabilityNotSupportedError,
    DetectionResult,
    ProjectAdapter,
    RuntimeBinding,
)

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_ENTRYPOINT_RE = re.compile(r"^(ata\.projects\.adapters\.[a-zA-Z0-9_]+):([A-Za-z][A-Za-z0-9_]*)$")


class AdapterRegistryError(ValueError):
    pass


@dataclass(frozen=True)
class AdapterManifest:
    adapter_id: str
    name: str
    version: str
    contract_version: str
    entrypoint: str
    description: str = ""
    supported_runtimes: tuple[str, ...] = ()
    capabilities: tuple[CapabilityName, ...] = ()
    runtime_bindings: tuple[RuntimeBinding, ...] = ()
    start_command: tuple[str, ...] = ()
    signal_sources: tuple[str, ...] = ()
    coverage_hook: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, source: str = "<manifest>") -> AdapterManifest:
        if not isinstance(data, dict):
            raise AdapterRegistryError(f"{source}: manifest must be an object")
        adapter_id = _req_str(data, "adapter_id", source)
        if not _ID_RE.fullmatch(adapter_id):
            raise AdapterRegistryError(f"{source}: invalid adapter_id")
        contract_version = _req_str(data, "contract_version", source)
        if contract_version not in SUPPORTED_CONTRACT_VERSIONS:
            raise AdapterRegistryError(
                f"{source}: unsupported contract_version '{contract_version}' (supported: {sorted(SUPPORTED_CONTRACT_VERSIONS)})"
            )
        entrypoint = _req_str(data, "entrypoint", source)
        if not _ENTRYPOINT_RE.fullmatch(entrypoint):
            raise AdapterRegistryError(f"{source}: entrypoint must be a trusted ata.projects.adapters module class")
        name = _req_str(data, "name", source)
        version = _req_str(data, "version", source)
        description = _opt_str(data, "description", source)
        runtimes = _str_tuple(data, "supported_runtimes", source)
        caps = _capabilities(data.get("capabilities"), source)
        bindings = _runtime_bindings(data.get("runtime_bindings", []), source)
        start_command = _str_tuple(data, "start_command", source)
        signal_sources = _str_tuple(data, "signal_sources", source)
        coverage_hook = _str_tuple(data, "coverage_hook", source)
        unknown = set(data) - {
            "adapter_id",
            "name",
            "version",
            "contract_version",
            "entrypoint",
            "description",
            "supported_runtimes",
            "capabilities",
            "runtime_bindings",
            "start_command",
            "signal_sources",
            "coverage_hook",
        }
        if unknown:
            raise AdapterRegistryError(f"{source}: unknown fields: {', '.join(sorted(unknown))}")
        return cls(
            adapter_id=adapter_id,
            name=name,
            version=version,
            contract_version=contract_version,
            entrypoint=entrypoint,
            description=description,
            supported_runtimes=runtimes,
            capabilities=caps,
            runtime_bindings=bindings,
            start_command=start_command,
            signal_sources=signal_sources,
            coverage_hook=coverage_hook,
        )

    @classmethod
    def load_json(cls, path: Path) -> AdapterManifest:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise AdapterRegistryError(f"{path}: invalid manifest JSON: {e}") from e
        if not isinstance(data, dict):
            raise AdapterRegistryError(f"{path}: manifest must be an object")
        return cls.from_dict(data, source=str(path))


def _req_str(data: dict[str, Any], key: str, source: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise AdapterRegistryError(f"{source}: '{key}' must be a non-empty string")
    return value.strip()


def _opt_str(data: dict[str, Any], key: str, source: str) -> str:
    value = data.get(key, "")
    if value is None:
        return ""
    if not isinstance(value, str):
        raise AdapterRegistryError(f"{source}: '{key}' must be a string")
    return value.strip()


def _str_tuple(data: dict[str, Any], key: str, source: str) -> tuple[str, ...]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(x, str) and x.strip() for x in value):
        raise AdapterRegistryError(f"{source}: '{key}' must be a list of strings")
    out = tuple(sorted({x.strip() for x in value}))
    return out


def _capabilities(value: Any, source: str) -> tuple[CapabilityName, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(x, str) for x in value):
        raise AdapterRegistryError(f"{source}: 'capabilities' must be a non-empty list")
    unknown = sorted(set(value) - set(ALL_CAPABILITIES))
    if unknown:
        raise AdapterRegistryError(f"{source}: unknown capabilities: {', '.join(unknown)}")
    # deterministic, de-duped, preserve canonical order
    wanted = set(value)
    return tuple(c for c in ALL_CAPABILITIES if c in wanted)


def _runtime_bindings(value: Any, source: str) -> tuple[RuntimeBinding, ...]:
    if not isinstance(value, list):
        raise AdapterRegistryError(f"{source}: 'runtime_bindings' must be a list")
    out: list[RuntimeBinding] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            raise AdapterRegistryError(f"{source}: runtime binding must be an object")
        name = _req_str(item, "name", source)
        if not _ID_RE.fullmatch(name):
            raise AdapterRegistryError(f"{source}: invalid runtime binding name")
        host_path = _req_str(item, "host_path", source)
        if not host_path.startswith("/") or ".." in Path(host_path).parts:
            raise AdapterRegistryError(f"{source}: host_path must be an absolute path without traversal")
        sandbox_path = _req_str(item, "sandbox_path", source)
        mode = item.get("mode", "ro")
        if mode != "ro":
            raise AdapterRegistryError(f"{source}: runtime binding mode must be 'ro'")
        if not sandbox_path.startswith("/opt/ata/runtime/"):
            raise AdapterRegistryError(f"{source}: sandbox_path must be under /opt/ata/runtime/")
        if name in seen:
            raise AdapterRegistryError(f"{source}: duplicate runtime binding '{name}'")
        seen.add(name)
        unknown = set(item) - {"name", "host_path", "sandbox_path", "mode"}
        if unknown:
            raise AdapterRegistryError(f"{source}: unknown runtime binding fields: {', '.join(sorted(unknown))}")
        out.append(RuntimeBinding(name=name, host_path=host_path, sandbox_path=sandbox_path, mode="ro"))
    return tuple(out)


class AdapterRegistry:
    def __init__(self) -> None:
        self._adapters: dict[str, ProjectAdapter] = {}
        self._manifests: dict[str, AdapterManifest] = {}

    def register(self, adapter: ProjectAdapter, *, manifest: AdapterManifest | None = None, source: str = "<adapter>") -> None:
        meta = _validate_adapter_instance(adapter, source=source)
        if manifest is not None:
            _validate_manifest_matches(meta, manifest, source=source)
            self._manifests[meta.adapter_id] = manifest
        existing = self._adapters.get(meta.adapter_id)
        if existing is not None:
            raise AdapterRegistryError(f"duplicate adapter id '{meta.adapter_id}'")
        self._adapters[meta.adapter_id] = adapter

    def load_manifest(self, manifest: AdapterManifest, *, source: str = "<manifest>") -> ProjectAdapter:
        module_name, class_name = _ENTRYPOINT_RE.match(manifest.entrypoint).groups()  # type: ignore[union-attr]
        module = importlib.import_module(module_name)
        cls = getattr(module, class_name, None)
        if cls is None:
            raise AdapterRegistryError(f"{source}: entrypoint class not found")
        adapter = cls()  # trusted built-in only
        _validate_manifest_matches(_validate_adapter_instance(adapter, source=source), manifest, source=source)
        self.register(adapter, manifest=manifest, source=source)
        return adapter

    def load_manifest_file(self, path: Path) -> ProjectAdapter:
        return self.load_manifest(AdapterManifest.load_json(path), source=str(path))

    def load_builtin_manifests(self, manifests_dir: Path | None = None) -> list[ProjectAdapter]:
        base = manifests_dir or Path(__file__).with_name("manifests")
        if not base.exists():
            return []
        loaded: list[ProjectAdapter] = []
        for path in sorted(base.glob("*.json")):
            manifest = AdapterManifest.load_json(path)
            if manifest.adapter_id in self._adapters:
                continue
            loaded.append(self.load_manifest(manifest, source=str(path)))
        return loaded

    def get(self, adapter_id: str) -> ProjectAdapter | None:
        return self._adapters.get(adapter_id)

    def list(self) -> list[ProjectAdapter]:
        return [self._adapters[k] for k in sorted(self._adapters)]

    def manifests(self) -> list[AdapterManifest]:
        return [self._manifests[k] for k in sorted(self._manifests)]

    def supports(self, adapter_id: str) -> bool:
        adapter = self._adapters.get(adapter_id)
        return adapter is not None and MIN_SUPPORTED_CAPABILITIES.issubset(set(adapter.capabilities()))

    def invoke(self, adapter_id: str, capability: str, *args: Any, **kwargs: Any) -> Any:
        adapter = self._adapters.get(adapter_id)
        if adapter is None or not adapter.supports(capability):
            raise CapabilityNotSupportedError(adapter_id, capability)
        return getattr(adapter, capability)(*args, **kwargs)

    def detect(self, root: Path) -> DetectionResult:
        best: DetectionResult | None = None
        best_adapter: ProjectAdapter | None = None
        for adapter in self.list():
            if not adapter.supports("detect"):
                continue
            result = adapter.detect(root)
            _normalize_detection(adapter, result)
            if not result.detected:
                continue
            if best is None or _rank(result, adapter) > _rank(best, best_adapter):
                best, best_adapter = result, adapter
        if best is None:
            return DetectionResult(
                adapter_id="none",
                detected=False,
                confidence=0.0,
                reasons=["No compatible adapter detected for this project."],
                capabilities=[],
                supported=False,
                unsupported_reason="No supported adapter was found. ATA currently supports MERN analysis and reports Python project capability metadata only.",
            )
        return best

    def analyze(self, root_path: str, *, adapter_id: str | None = None) -> dict[str, Any]:
        from ata.analysis.mern import analyze_project

        root = Path(root_path)
        adapter = self.get(adapter_id) if adapter_id else None
        if adapter is None:
            detection = self.detect(root)
            adapter = self.get(detection.adapter_id)
            if adapter is None:
                return {
                    "adapter_id": "none",
                    "root": str(root),
                    "profile": {
                        "adapter_id": "none",
                        "root_name": root.name,
                        "frameworks": [],
                        "scripts": {},
                        "env_key_names": [],
                        "test_frameworks": [],
                        "metadata": {},
                        "detection": {
                            "adapter_id": "none",
                            "detected": False,
                            "confidence": 0.0,
                            "reasons": detection.reasons,
                            "capabilities": [],
                            "supported": False,
                            "unsupported_reason": detection.unsupported_reason,
                        },
                    },
                    "summary": {
                        "file_count": 0,
                        "symbol_count": 0,
                        "surface_count": 0,
                        "api_endpoint_count": 0,
                        "test_case_count": 0,
                        "frameworks": [],
                        "test_frameworks": [],
                        "env_key_count": 0,
                        "script_count": 0,
                        "detection_confidence": 0.0,
                        "capabilities": [],
                        "supported": False,
                    },
                    "source_files": [],
                    "symbols": [],
                    "surfaces": [],
                    "test_cases": [],
                    "capabilities": [],
                    "supported": False,
                    "unsupported_reason": detection.unsupported_reason,
                }
        if not adapter.supports("profile"):
            raise CapabilityNotSupportedError(adapter.id, "profile")
        return analyze_project(root_path, adapter=adapter)


def _validate_adapter_instance(adapter: ProjectAdapter, *, source: str) -> AdapterMetadata:
    meta = getattr(adapter, "metadata", None)
    if not isinstance(meta, AdapterMetadata):
        raise AdapterRegistryError(f"{source}: adapter.metadata must be AdapterMetadata")
    if not _ID_RE.fullmatch(meta.adapter_id):
        raise AdapterRegistryError(f"{source}: invalid adapter_id")
    if meta.contract_version not in SUPPORTED_CONTRACT_VERSIONS:
        raise AdapterRegistryError(f"{source}: unsupported contract version '{meta.contract_version}'")
    caps = tuple(c for c in ALL_CAPABILITIES if c in set(meta.capabilities))
    if tuple(meta.capabilities) != caps:
        raise AdapterRegistryError(f"{source}: capabilities must be unique, known, and in canonical order")
    if adapter.id != meta.adapter_id:
        raise AdapterRegistryError(f"{source}: adapter.id must match metadata.adapter_id")
    if tuple(adapter.capabilities()) != caps:
        raise AdapterRegistryError(f"{source}: adapter.capabilities() must match metadata")
    for cap in caps:
        if not callable(getattr(adapter, cap, None)):
            raise AdapterRegistryError(f"{source}: adapter missing capability method '{cap}'")
    for cap in ALL_CAPABILITIES:
        if cap not in caps and _method_implemented(adapter, cap):
            # method exists but capability not declared: reject to avoid accidental invocation.
            raise AdapterRegistryError(f"{source}: undeclared capability method '{cap}'")
    return meta


def _method_implemented(adapter: object, name: str) -> bool:
    # For our builtin adapters we require undeclared methods to be absent or raise.
    fn = getattr(type(adapter), name, None)
    return fn is not None and fn is not getattr(ProjectAdapter, name, None) and name not in {"detect", "profile", "capabilities", "supports", "id"}


def _validate_manifest_matches(meta: AdapterMetadata, manifest: AdapterManifest, *, source: str) -> None:
    if meta.adapter_id != manifest.adapter_id:
        raise AdapterRegistryError(f"{source}: manifest adapter_id does not match adapter")
    if meta.contract_version != manifest.contract_version:
        raise AdapterRegistryError(f"{source}: manifest contract_version does not match adapter")
    if meta.version != manifest.version:
        raise AdapterRegistryError(f"{source}: manifest version does not match adapter")
    if tuple(meta.capabilities) != tuple(manifest.capabilities):
        raise AdapterRegistryError(f"{source}: manifest capabilities do not match adapter")
    if tuple(meta.runtime_bindings) != tuple(manifest.runtime_bindings):
        raise AdapterRegistryError(f"{source}: manifest runtime_bindings do not match adapter")
    if (meta.start_command, meta.signal_sources, meta.coverage_hook) != (
        manifest.start_command, manifest.signal_sources, manifest.coverage_hook
    ):
        raise AdapterRegistryError(f"{source}: manifest runtime metadata does not match adapter")


def _normalize_detection(adapter: ProjectAdapter, result: DetectionResult) -> DetectionResult:
    result.capabilities = list(adapter.capabilities())
    result.supported = MIN_SUPPORTED_CAPABILITIES.issubset(set(result.capabilities))
    if not result.supported and not result.unsupported_reason:
        result.unsupported_reason = "Adapter detected signals but does not declare minimum supported capabilities."
    if not result.detected:
        result.supported = False
    return result


def _rank(result: DetectionResult, adapter: ProjectAdapter | None) -> tuple[int, float, str]:
    if adapter is None:
        return (0, 0.0, "")
    caps = len(adapter.capabilities())
    supported = 1 if result.supported and result.detected else 0
    detected = 1 if result.detected else 0
    return (supported, float(result.confidence) + (0.01 * caps) + (0.1 * detected), adapter.id)


def default_registry() -> AdapterRegistry:
    reg = AdapterRegistry()
    # Built-ins are trusted local classes; manifests validate identity/contract metadata.
    from .mern import MernAdapter
    from .python_adapter import PythonAdapter

    reg.register(MernAdapter())
    reg.register(PythonAdapter())
    reg.load_builtin_manifests()  # validates shipped manifests against registered built-ins
    return reg
