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


def resolve_authenticated_operator(x_api_token: Optional[str]) -> Optional[str]:
    """Return the authenticated operator identity derived from token config, or None if unauthorized."""
    cfg = get_settings()
    token_map = cfg.token_identity_map
    shared_expected = cfg.api_auth_token.strip()

    if not token_map and not shared_expected:
        # Unauthenticated dev/test mode only (production startup refuses empty tokens).
        return "local-dev-operator"

    if not x_api_token:
        return None

    for tok, ident in token_map.items():
        if secrets.compare_digest(x_api_token, tok):
            return ident

    if shared_expected and secrets.compare_digest(x_api_token, shared_expected):
        return "authenticated-operator"

    return None


def verify_operator_token(x_api_token: Optional[str] = Header(default=None)) -> str:
    """Enforce API_AUTH_TOKEN / API_AUTH_TOKENS header and return derived operator identity."""
    identity = resolve_authenticated_operator(x_api_token)
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-API-Token header.",
        )
    return identity
