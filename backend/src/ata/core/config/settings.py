"""Local-first configuration. No secrets stored; env key names only elsewhere."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# Saher occupies these; ATA must never bind them.
SAHER_OCCUPIED_PORTS: frozenset[int] = frozenset({80, 3000, 4000, 6379, 8001, 27017})
DEFAULT_API_PORT = 8100
DEFAULT_DASHBOARD_PORT = 3100
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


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

    @field_validator("log_max_bytes")
    @classmethod
    def _log_max_bytes(cls, v: int) -> int:
        if not (1024 <= v <= 100_000_000):
            raise ValueError("log_max_bytes must be between 1024 and 100000000")
        return v

    @field_validator("log_backup_count")
    @classmethod
    def _log_backup_count(cls, v: int) -> int:
        if not (1 <= v <= 100):
            raise ValueError("log_backup_count must be between 1 and 100")
        return v

    @field_validator("max_log_emit_bytes")
    @classmethod
    def _max_log_emit_bytes(cls, v: int) -> int:
        if not (256 <= v <= 1_000_000):
            raise ValueError("max_log_emit_bytes must be between 256 and 1000000")
        return v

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

    def ensure_dirs(self) -> None:
        for p in (self.data_dir, self.log_dir, self.runs_dir, self.data_dir / "logs"):
            p.mkdir(parents=True, exist_ok=True)


def get_settings() -> Settings:
    return Settings()
