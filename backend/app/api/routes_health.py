"""Health, readiness, and non-sensitive system configuration endpoints."""

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import get_orchestrator, verify_operator_token
from app.config import get_settings
from app.database.session import get_db
from app.orchestrator.workflow import OperationsWorkflowOrchestrator

router = APIRouter(prefix="/api", tags=["health"])


@router.get("/health")
def health_check():
    """Liveness probe used by Docker and Kubernetes."""
    return {"status": "ok", "service": "intelligent-k8s-operations-backend"}


@router.get("/health/ready")
def readiness_check(db: Session = Depends(get_db)):
    """Readiness probe verifying database connectivity."""
    db.execute(text("SELECT 1"))
    return {"status": "ready", "database": "connected"}


@router.get("/system/info", dependencies=[Depends(verify_operator_token)])
def system_info(orchestrator: OperationsWorkflowOrchestrator = Depends(get_orchestrator)):
    """Non-sensitive runtime status shown in the React dashboard header."""
    settings = get_settings()
    prom = orchestrator.prometheus.check_health()
    return {
        "app_name": settings.app_name,
        "environment": settings.app_env,
        "k8s_mode": settings.k8s_mode,
        "data_source": orchestrator.cluster_client.data_source,
        "is_mock": orchestrator.cluster_client.is_mock,
        "ai_provider": settings.ai_provider,
        "remediation_enabled": settings.remediation_enabled,
        "readonly_namespaces": settings.readonly_namespace_list,
        "allowed_namespaces": settings.allowed_namespace_list,
        "prometheus": prom,
    }
