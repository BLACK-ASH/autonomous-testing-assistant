"""Local-first configuration. No secrets stored; env key names only elsewhere."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# Saher occupies these; ATA must never bind them.
SAHER_OCCUPIED_PORTS: frozenset[int] = frozenset({80, 3000, 4000, 6379, 8001, 27017})
DEFAULT_API_PORT = 8100
DEFAULT_DASHBOARD_PORT = 3100
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
SETTINGS_FILENAME = "settings.json"

# Settings that operators may change through the local Settings UI/API.
# Security invariants (host, blocked ports, external bind, dev emit, roots) are excluded.
MUTABLE_SETTINGS_FIELDS: frozenset[str] = frozenset(
    {
        "api_port",
        "dashboard_port",
        "log_level",
        "log_max_bytes",
        "log_backup_count",
        "redaction_extra_keys",
        "retention_enabled",
        "retention_days",
        "retention_max_runs",
        "max_concurrent_executions",
        "default_execution_timeout_s",
        "max_execution_timeout_s",
        "max_inline_tests",
        "max_test_timeout_s",
        "max_export_bytes",
    }
)
_EXTRA_KEY_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")


def _int_range(lo: int, hi: int, label: str):
    @field_validator(label)
    @classmethod
    def _check(cls, v: int) -> int:
        if not (lo <= v <= hi):
            raise ValueError(f"{label} must be between {lo} and {hi}")
        return v

    return _check


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ATA_", extra="ignore")

    api_host: str = "127.0.0.1"
    api_port: int = DEFAULT_API_PORT
    dashboard_port: int = DEFAULT_DASHBOARD_PORT
    data_dir: Path = Field(default_factory=lambda: Path("data"))
    log_level: str = "INFO"
    log_max_bytes: int = 5_000_000
    log_backup_count: int = 5
    # Dev-only diagnostics endpoint. Disabled by default.
    enable_dev_log_emit: bool = False
    max_log_emit_bytes: int = 16_384
    # Unsafe external bind is opt-in only.
    allow_external_bind: bool = False
    # Internal guard; always unioned with Saher ports.
    blocked_ports: frozenset[int] = SAHER_OCCUPIED_PORTS
    # Project paths must resolve under one of these roots (no secrets copied).
    # Comma-separated env var supported: ATA_ALLOWED_PROJECT_ROOTS=/a,/b
    allowed_project_roots: Annotated[list[str], NoDecode] = Field(default_factory=lambda: [str(Path.home())])

    # Phase 4: redaction, retention, runner limits (all additive, safe defaults).
    redaction_extra_keys: Annotated[list[str], NoDecode] = Field(default_factory=list)
    retention_enabled: bool = True
    retention_days: int = 30
    retention_max_runs: int = 100
    max_concurrent_executions: int = 2
    default_execution_timeout_s: int = 120
    max_execution_timeout_s: int = 600
    max_inline_tests: int = 20
    max_test_timeout_s: int = 300
    max_export_bytes: int = 10_000_000

    @field_validator("api_port", "dashboard_port")
    @classmethod
    def _port_range(cls, v: int) -> int:
        if not (1 <= v <= 65535):
            raise ValueError("port must be between 1 and 65535")
        return v

    @field_validator("log_level")
    @classmethod
    def _log_level(cls, v: str) -> str:
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        upper = v.upper()
        if upper not in allowed:
            raise ValueError(f"log_level must be one of {sorted(allowed)}")
        return upper

    _check_log_max_bytes = _int_range(1024, 100_000_000, "log_max_bytes")
    _check_log_backup_count = _int_range(1, 100, "log_backup_count")
    _check_max_log_emit_bytes = _int_range(256, 1_000_000, "max_log_emit_bytes")
    _check_retention_days = _int_range(1, 3650, "retention_days")
    _check_retention_max_runs = _int_range(1, 10_000, "retention_max_runs")
    _check_max_concurrent_executions = _int_range(1, 8, "max_concurrent_executions")
    _check_default_execution_timeout_s = _int_range(5, 600, "default_execution_timeout_s")
    _check_max_execution_timeout_s = _int_range(30, 1800, "max_execution_timeout_s")
    _check_max_inline_tests = _int_range(1, 50, "max_inline_tests")
    _check_max_test_timeout_s = _int_range(1, 600, "max_test_timeout_s")
    _check_max_export_bytes = _int_range(100_000, 50_000_000, "max_export_bytes")

    @field_validator("redaction_extra_keys", mode="before")
    @classmethod
    def _parse_extra_keys(cls, v: object) -> list[str]:
        if v is None:
            return []
        if isinstance(v, str):
            parts = [p.strip().lower() for p in v.split(",")]
        elif isinstance(v, (list, tuple, set)):
            parts = [str(p).strip().lower() for p in v]
        else:
            raise TypeError("redaction_extra_keys must be a list or comma-separated string")
        out = [p for p in parts if p]
        if any(not _EXTRA_KEY_RE.fullmatch(p) for p in out):
            raise ValueError("redaction_extra_keys entries must be simple key names")
        if len(out) > 50:
            raise ValueError("redaction_extra_keys supports at most 50 entries")
        return sorted(set(out))

    @field_validator("allowed_project_roots", mode="before")
    @classmethod
    def _parse_roots(cls, v: object) -> list[str]:
        if v is None:
            return [str(Path.home())]
        if isinstance(v, str):
            parts = [p.strip() for p in v.split(",")]
            return [p for p in parts if p]
        if isinstance(v, list):
            return [str(x) for x in v]
        raise ValueError("allowed_project_roots must be a list or comma-separated string")

    @field_validator("allowed_project_roots")
    @classmethod
    def _roots_non_empty(cls, v: object) -> list[str]:
        items = v if isinstance(v, list) else [str(v)]
        roots = [str(Path(str(x)).expanduser()) for x in items if str(x).strip()]
        if not roots:
            raise ValueError("allowed_project_roots must not be empty")
        return roots

    @model_validator(mode="after")
    def _validate_security(self) -> Settings:
        # Always block Saher ports, even if env tries to override blocked_ports.
        object.__setattr__(self, "blocked_ports", frozenset(self.blocked_ports) | SAHER_OCCUPIED_PORTS)
        object.__setattr__(self, "allowed_project_roots", [str(Path(x).expanduser()) for x in self.allowed_project_roots])
        if self.api_host not in _LOOPBACK_HOSTS and not self.allow_external_bind:
            raise ValueError("api_host must be loopback unless allow_external_bind=true")
        self.validate_ports()
        if self.default_execution_timeout_s > self.max_execution_timeout_s:
            raise ValueError("default_execution_timeout_s must be <= max_execution_timeout_s")
        if self.max_test_timeout_s > self.max_execution_timeout_s:
            raise ValueError("max_test_timeout_s must be <= max_execution_timeout_s")
        return self

    def validate_ports(self) -> None:
        for name, port in ("api_port", self.api_port), ("dashboard_port", self.dashboard_port):
            if port in self.blocked_ports:
                raise ValueError(f"{name}={port} conflicts with occupied Saher port")
        if self.api_port == self.dashboard_port:
            raise ValueError("api_port and dashboard_port must differ")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "ata.db"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs" / "system"

    @property
    def runs_dir(self) -> Path:
        return self.data_dir / "runs"

    @property
    def settings_path(self) -> Path:
        return self.data_dir / SETTINGS_FILENAME

    def ensure_dirs(self) -> None:
        for p in (self.data_dir, self.log_dir, self.runs_dir, self.data_dir / "logs"):
            p.mkdir(parents=True, exist_ok=True)


def load_settings(data_dir: Path | None = None) -> Settings:
    """Load env config with an optional local settings.json overlay (env wins)."""
    base = Settings() if data_dir is None else Settings(data_dir=data_dir)
    path = Path(data_dir) / SETTINGS_FILENAME if data_dir is not None else base.settings_path
    if not path.is_file():
        return base
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return base
    if not isinstance(raw, dict):
        return base
    overlay = {
        k: v
        for k, v in raw.items()
        if k in MUTABLE_SETTINGS_FIELDS and f"ATA_{k.upper()}" not in os.environ
    }
    if not overlay:
        return base
    data = base.model_dump()
    data.update(overlay)
    return Settings(**data)


def validate_settings_patch(current: Settings, patch: dict[str, Any]) -> Settings:
    """Validate a Settings UI patch; never allow weakening security controls."""
    if not isinstance(patch, dict):
        raise TypeError("settings patch must be an object")
    unknown = set(patch) - MUTABLE_SETTINGS_FIELDS
    if unknown:
        raise ValueError(f"immutable or unknown settings: {', '.join(sorted(unknown))}")
    if "retention_enabled" in patch and patch["retention_enabled"] is not True:
        raise ValueError("retention_enabled must remain true")
    data = current.model_dump()
    data.update(patch)
    return Settings(**data)


def save_settings(settings: Settings) -> Path:
    """Persist only validated mutable settings; never write secrets or invariants."""
    settings.ensure_dirs()
    path = settings.settings_path
    data = {k: getattr(settings, k) for k in sorted(MUTABLE_SETTINGS_FIELDS)}
    data["redaction_extra_keys"] = list(settings.redaction_extra_keys)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def public_settings(settings: Settings) -> dict[str, Any]:
    """Safe settings view for the local UI (no host paths or secrets)."""
    data = {k: getattr(settings, k) for k in sorted(MUTABLE_SETTINGS_FIELDS)}
    data.update(
        {
            "api_host": settings.api_host,
            "blocked_ports": sorted(settings.blocked_ports),
            "security": {
                "loopback_only": settings.api_host in _LOOPBACK_HOSTS,
                "saher_ports_blocked": sorted(SAHER_OCCUPIED_PORTS),
                "builtin_redaction_always_on": True,
                "environment_only_fields": sorted(
                    set(Settings.model_fields) - MUTABLE_SETTINGS_FIELDS - {"api_host", "blocked_ports"}
                ),
            },
        }
    )
    return data


def get_settings() -> Settings:
    return load_settings()
