"""Shared FastAPI dependencies (orchestrator, monitor, EKS connector, and API token auth)."""

from functools import lru_cache
import secrets
from typing import Optional

from fastapi import Header, HTTPException, status

from app.config import get_settings
from app.orchestrator.workflow import OperationsWorkflowOrchestrator
from app.services.auto_monitor import AutoMonitorService
from app.services.eks_connector import EKSClusterConnector


@lru_cache
def get_orchestrator() -> OperationsWorkflowOrchestrator:
    return OperationsWorkflowOrchestrator(settings=get_settings())


@lru_cache
def get_auto_monitor() -> AutoMonitorService:
    return AutoMonitorService(orchestrator=get_orchestrator(), settings=get_settings())


@lru_cache
def get_eks_connector() -> EKSClusterConnector:
    return EKSClusterConnector(orchestrator=get_orchestrator())


def verify_operator_token(x_api_token: Optional[str] = Header(default=None)) -> None:
    """Enforce API_AUTH_TOKEN header on all non-health endpoints when configured."""
    expected = get_settings().api_auth_token.strip()
    if expected:
        if not x_api_token or not secrets.compare_digest(x_api_token, expected):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing X-API-Token header.",
            )
