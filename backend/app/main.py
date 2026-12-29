"""FastAPI entrypoint for the Intelligent Kubernetes Operations Platform."""

from contextlib import asynccontextmanager
import logging

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import (
    routes_approvals,
    routes_cluster,
    routes_eks,
    routes_health,
    routes_history,
    routes_monitor,
    routes_workflows,
)
from app.api.deps import get_auto_monitor, verify_operator_token
from app.config import Settings, get_settings
from app.database.session import init_db
from app.logging_config import configure_logging

settings = get_settings()
configure_logging(settings.log_level)
logger = logging.getLogger(__name__)


def validate_startup_security(cfg: Settings) -> None:
    """Refuse to start in production without API_AUTH_TOKEN or API_AUTH_TOKENS configured."""
    has_token = bool(cfg.api_auth_token.strip()) or bool(cfg.token_identity_map)
    if cfg.app_env.lower().strip() == "production" and not has_token:
        raise RuntimeError(
            "Refusing to start in production without API_AUTH_TOKEN or API_AUTH_TOKENS set. "
            "Set a strong token via environment variable or Secret."
        )


@asynccontextmanager
async def lifespan(_app: FastAPI):
    current_settings = get_settings()
    validate_startup_security(current_settings)
    logger.info(
        "Starting %s (env=%s, k8s_mode=%s, ai_provider=%s, allowed_ns=%s)",
        current_settings.app_name,
        current_settings.app_env,
        current_settings.k8s_mode,
        current_settings.ai_provider,
        current_settings.allowed_namespace_list,
    )
    init_db()
    try:
        from app.database.session import SessionLocal
        from app.rag.retriever import TroubleshootingRetriever

        rag_db = SessionLocal()
        try:
            synced = TroubleshootingRetriever().sync_to_db(rag_db)
            logger.info("Indexed %d troubleshooting guide(s) into vector store.", synced)
        finally:
            rag_db.close()
    except Exception as exc:
        logger.warning("Troubleshooting guide vector sync skipped: %s", exc)
    monitor = get_auto_monitor()
    await monitor.start_background_loop()
    yield
    await monitor.stop_background_loop()
    logger.info("Shutting down %s", current_settings.app_name)


app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description=(
        "AI-powered Kubernetes operations assistant with six specialized agents, "
        "LangGraph orchestration, strict RBAC & policy validation, human approval, "
        "controlled remediation, and post-change verification."
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled error on %s %s: %s", request.method, request.url.path, exc)
    return JSONResponse(
        status_code=500,
        content={"detail": "An internal server error occurred. Check backend logs for details."},
    )


_auth_dep = [Depends(verify_operator_token)]
app.include_router(routes_health.router)
app.include_router(routes_cluster.router, dependencies=_auth_dep)
app.include_router(routes_eks.router, dependencies=_auth_dep)
app.include_router(routes_monitor.router, dependencies=_auth_dep)
app.include_router(routes_workflows.router, dependencies=_auth_dep)
app.include_router(routes_approvals.router, dependencies=_auth_dep)
app.include_router(routes_history.router, dependencies=_auth_dep)


@app.get("/")
def root():
    return {
        "name": settings.app_name,
        "version": "1.0.0",
        "docs": "/docs",
        "health": "/api/health",
    }
