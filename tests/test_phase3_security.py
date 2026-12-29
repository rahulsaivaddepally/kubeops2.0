"""Phase 3 regression tests: authentication, production guard, Ingress default, and secret redaction."""

import logging
import os
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.logging_config import SecretRedactingFilter
from app.security.sanitizer import redact_text


def _make_auth_client(tmp_path, monkeypatch, token="s3cr3t-operator-token", app_env="development"):
    db_url = f"sqlite:///{(tmp_path / 'p3_auth.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("K8S_MODE", "mock")
    monkeypatch.setenv("AI_PROVIDER", "mock")
    monkeypatch.setenv("APP_ENV", app_env)
    monkeypatch.setenv("API_AUTH_TOKEN", token)
    monkeypatch.setenv("ALLOWED_NAMESPACES", "dev-team")
    monkeypatch.setenv("READONLY_NAMESPACES", "dev-team,test-team,default")
    monkeypatch.setenv("AUTO_MONITOR_ENABLED", "false")

    from app.api.deps import get_orchestrator
    from app.database import session as db_session_module
    from app.kubernetes.cluster_client import reset_mock_cluster
    from app.main import app

    get_settings.cache_clear()
    get_orchestrator.cache_clear()
    db_session_module.reconfigure_engine(db_url)
    reset_mock_cluster()
    return TestClient(app)


# --- 3.2: All non-health endpoints require X-API-Token when API_AUTH_TOKEN is configured ---

@pytest.mark.parametrize(
    "method,path,json_body",
    [
        ("GET", "/api/system/info", None),
        ("GET", "/api/cluster/overview", None),
        ("GET", "/api/cluster/pods/dev-team/crashloop-demo-6f89b7c4d-x2k9p/logs", None),
        ("POST", "/api/cluster/rbac-check", {"namespace": "dev-team", "resource_kind": "Deployment", "verb": "patch"}),
        ("POST", "/api/cluster/mock/reset", None),
        ("POST", "/api/workflows/diagnose", {"namespace": "dev-team", "requested_by": "alice"}),
        ("GET", "/api/approvals", None),
        ("GET", "/api/history/audit-logs", None),
    ],
)
def test_non_health_endpoints_require_api_token(tmp_path, monkeypatch, method, path, json_body):
    client = _make_auth_client(tmp_path, monkeypatch, token="s3cr3t-operator-token")
    with client:
        # Health endpoints remain open for K8s probes
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/health/ready").status_code == 200

        # Missing token -> 401
        res_missing = client.request(method, path, json=json_body)
        assert res_missing.status_code == 401, f"{method} {path} returned {res_missing.status_code} without token"

        # Wrong token -> 401
        res_wrong = client.request(method, path, json=json_body, headers={"X-API-Token": "wrong"})
        assert res_wrong.status_code == 401

        # Correct token -> succeeds (not 401)
        res_ok = client.request(method, path, json=json_body, headers={"X-API-Token": "s3cr3t-operator-token"})
        assert res_ok.status_code in (200, 201), f"{method} {path} returned {res_ok.status_code} with valid token"


def test_production_refuses_to_start_without_api_auth_token():
    from app.main import validate_startup_security

    insecure = Settings(app_env="production", api_auth_token="", database_url="sqlite:///:memory:")
    with pytest.raises(RuntimeError, match="API_AUTH_TOKEN"):
        validate_startup_security(insecure)


def test_ingress_and_helm_default_to_internal_scheme():
    root = Path(__file__).resolve().parent.parent
    raw_ingress = yaml.safe_load((root / "kubernetes/ingress/ingress.yaml").read_text(encoding="utf-8"))
    helm_values = yaml.safe_load((root / "helm/application/values.yaml").read_text(encoding="utf-8"))

    assert raw_ingress["metadata"]["annotations"]["alb.ingress.kubernetes.io/scheme"] == "internal"
    assert helm_values["ingress"]["annotations"]["alb.ingress.kubernetes.io/scheme"] == "internal"


# --- 3.3: Extended secret redaction shared between sanitizer.py and logging_config.py ---

@pytest.mark.parametrize(
    "raw,secret",
    [
        ("DB startup failed: password=super_secret_pw connected", "super_secret_pw"),
        ('config loaded: api_key="sk-live-9876543210"', "sk-live-9876543210"),
        ("connecting to postgres://admin:TopSecret123@db.internal:5432/k8sops", "TopSecret123"),
        ("postgresql+psycopg://k8sops:MyDbPass@postgres:5432/k8sops", "MyDbPass"),
        ('{"secret": "my-json-secret"}', "my-json-secret"),
        ("token=eyJhbGciOiJIUzI1NiJ9.payload.sig", "eyJhbGciOiJIUzI1NiJ9.payload.sig"),
    ],
)
def test_redact_text_and_logging_filter_mask_secrets(raw, secret):
    cleaned = redact_text(raw)
    assert secret not in cleaned, f"Secret leaked in redact_text: {cleaned}"

    record = logging.LogRecord("test", logging.INFO, __file__, 1, raw, (), None)
    SecretRedactingFilter().filter(record)
    assert secret not in record.getMessage(), f"Secret leaked in logging filter: {record.getMessage()}"


# --- 3.1: Frontend API client sends X-API-Token from sessionStorage (static check) ---

def test_frontend_api_client_sends_x_api_token_from_session_storage():
    root = Path(__file__).resolve().parent.parent
    api_js = (root / "frontend/src/services/api.js").read_text(encoding="utf-8")
    assert "X-API-Token" in api_js
    assert "sessionStorage" in api_js
    assert "import.meta.env.VITE_API_AUTH_TOKEN" not in api_js
