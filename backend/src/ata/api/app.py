"""FastAPI app foundation (Phase 0). Local-first, no auth, no secrets exposed."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from ata import __version__
from ata.core.config.settings import load_settings
from ata.core.db import db_session
from ata.core.logging.broker import LogBroker
from ata.core.logging.logger import configure_logging, get_logger

from .routes import (
    errors_router,
    executions_router,
    health_router,
    history_router,
    logs_router,
    projects_router,
    reports_router,
    settings_router,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = load_settings()
    settings.ensure_dirs()
    configure_logging(
        log_dir=settings.log_dir,
        level=settings.log_level,
        max_bytes=settings.log_max_bytes,
        backup_count=settings.log_backup_count,
        extra_redaction_keys=tuple(settings.redaction_extra_keys),
    )
    # Ensure DB exists/migrated.
    with db_session(settings.db_path):
        pass
    from ata.core.retention import apply_retention
    try:
        apply_retention(settings)
    except Exception as e:  # noqa: BLE001 - retention must never block startup
        get_logger("retention").warning("retention cleanup skipped", error=str(e))
    app.state.settings = settings
    app.state.log_broker = LogBroker(extra_redaction_keys=tuple(settings.redaction_extra_keys))
    from ata.execution.orchestrator import ExecutionOrchestrator
    app.state.execution_orchestrator = ExecutionOrchestrator(settings, app.state.log_broker)
    try:
        app.state.execution_orchestrator.set_loop(__import__("asyncio").get_running_loop())
    except RuntimeError:
        pass
    log = get_logger("api")
    log.info("backend started", api_port=settings.api_port, data_dir=str(settings.data_dir))
    yield
    log.info("backend stopped")


def create_app() -> FastAPI:
    settings = load_settings()  # validates ports early
    app = FastAPI(title="Autonomous Testing Assistant", version=__version__, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            f"http://localhost:{settings.dashboard_port}",
            f"http://127.0.0.1:{settings.dashboard_port}",
        ],
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["content-type"],
    )
    app.include_router(health_router)
    app.include_router(logs_router)
    app.include_router(projects_router)
    app.include_router(executions_router)
    app.include_router(errors_router)
    app.include_router(settings_router)
    app.include_router(history_router)
    app.include_router(reports_router)
    return app
