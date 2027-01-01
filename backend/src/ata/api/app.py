"""FastAPI app foundation. Local-first, loopback-only, authenticated, no secrets exposed."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from ata import __version__
from ata.api.security import LocalOriginAuthMiddleware, allowed_origins, load_or_create_local_token
from ata.core.config.settings import load_settings
from ata.core.db import db_session
from ata.core.logging.broker import LogBroker
from ata.core.logging.logger import configure_logging, get_logger

from .routes import (
    auth_router,
    errors_router,
    executions_router,
    health_router,
    history_router,
    logs_router,
    monitoring_router,
    projects_router,
    reports_router,
    settings_router,
    test_suite_router,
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
    app.state.local_token = load_or_create_local_token(settings.data_dir, os.environ.get("ATA_API_TOKEN"))
    app.state.log_broker = LogBroker(extra_redaction_keys=tuple(settings.redaction_extra_keys))
    from ata.execution.queue import recover_interrupted
    recover_interrupted(settings.db_path, settings.runs_dir)
    from ata.execution.orchestrator import ExecutionOrchestrator
    app.state.execution_orchestrator = ExecutionOrchestrator(settings, app.state.log_broker)
    try:
        app.state.execution_orchestrator.set_loop(__import__("asyncio").get_running_loop())
    except RuntimeError:
        pass
    from ata.monitoring.service import MonitoringService

    app.state.monitoring_broker = LogBroker(queue_size=512, extra_redaction_keys=tuple(settings.redaction_extra_keys))
    monitoring_service = MonitoringService(settings, app.state.monitoring_broker)
    monitoring_service.set_loop(__import__("asyncio").get_running_loop())
    app.state.monitoring_service = monitoring_service
    log = get_logger("api")
    log.info("backend started", api_port=settings.api_port, data_dir=str(settings.data_dir))
    try:
        yield
    finally:
        import asyncio

        try:
            await asyncio.to_thread(monitoring_service.shutdown)
        except Exception as e:  # noqa: BLE001 - shutdown must always complete
            log.warning("monitoring shutdown failed", error=type(e).__name__)
        log.info("backend stopped")


def create_app() -> FastAPI:
    settings = load_settings()  # validates ports early
    app = FastAPI(title="Autonomous Testing Assistant", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.local_token = load_or_create_local_token(settings.data_dir, os.environ.get("ATA_API_TOKEN"))
    app.add_middleware(LocalOriginAuthMiddleware)
    # CORS added last so it wraps auth and answers preflight before auth checks.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=sorted(allowed_origins(settings.api_port, settings.dashboard_port)),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["content-type", "x-ata-token", "authorization"],
    )
    app.include_router(auth_router)
    app.include_router(health_router)
    app.include_router(logs_router)
    app.include_router(projects_router)
    app.include_router(executions_router)
    app.include_router(errors_router)
    app.include_router(settings_router)
    app.include_router(history_router)
    app.include_router(reports_router)
    app.include_router(test_suite_router)
    app.include_router(monitoring_router)
    return app
