from .auth import router as auth_router
from .errors import router as errors_router
from .executions import router as executions_router
from .health import router as health_router
from .history import router as history_router
from .logs import router as logs_router
from .monitoring import router as monitoring_router
from .projects import router as projects_router
from .reports import router as reports_router
from .settings import router as settings_router
from .test_suite import router as test_suite_router

__all__ = [
    "auth_router",
    "errors_router",
    "executions_router",
    "health_router",
    "history_router",
    "logs_router",
    "monitoring_router",
    "projects_router",
    "reports_router",
    "settings_router",
    "test_suite_router",
]
