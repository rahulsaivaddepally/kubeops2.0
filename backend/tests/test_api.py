"""FastAPI REST API integration tests (uses mock cluster + temporary SQLite DB)."""

import os
from pathlib import Path
import sys

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


@pytest.fixture()
def api_client(tmp_path):
    db_file = tmp_path / "api_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    os.environ["DATABASE_URL"] = db_url
    os.environ["K8S_MODE"] = "mock"
    os.environ["AI_PROVIDER"] = "mock"
    os.environ["ALLOWED_NAMESPACES"] = "dev-team"
    os.environ["READONLY_NAMESPACES"] = "dev-team,test-team,default"
    os.environ["API_AUTH_TOKEN"] = ""
    os.environ["APP_ENV"] = "test"
    os.environ["AUTO_MONITOR_ENABLED"] = "false"

    from app.config import get_settings
    get_settings.cache_clear()

    from fastapi.testclient import TestClient
    from app.api.deps import get_orchestrator
    get_orchestrator.cache_clear()

    from app.database import session as db_session_module
    from app.kubernetes.cluster_client import reset_mock_cluster
    db_session_module.reconfigure_engine(db_url)
    reset_mock_cluster()

    from app.main import app

    with TestClient(app) as client:
        yield client


def test_health_and_system_info(api_client):
    assert api_client.get("/api/health").status_code == 200
    assert api_client.get("/api/health/ready").status_code == 200
    info = api_client.get("/api/system/info").json()
    assert info["is_mock"] is True
    assert info["ai_provider"] == "mock"


def test_cluster_overview_and_rbac_check(api_client):
    ov = api_client.get("/api/cluster/overview")
    assert ov.status_code == 200
    assert ov.json()["totals"]["failed_pods"] == 4

    allow = api_client.post(
        "/api/cluster/rbac-check",
        json={"namespace": "dev-team", "resource_kind": "Deployment", "verb": "patch"},
    )
    assert allow.json()["allowed"] is True

    deny = api_client.post(
        "/api/cluster/rbac-check",
        json={"namespace": "test-team", "resource_kind": "Deployment", "verb": "patch"},
    )
    assert deny.json()["allowed"] is False


def test_diagnose_and_approve_api_flow(api_client):
    diag = api_client.post(
        "/api/workflows/diagnose",
        json={"namespace": "dev-team", "target_deployment": "oomkilled-demo", "requested_by": "qa-user"},
    )
    assert diag.status_code == 201
    body = diag.json()
    assert body["status"] == "awaiting_approval"
    assert len(body["recommendations"]) == 1

    rec_id = body["recommendations"][0]["id"]
    approve = api_client.post(
        f"/api/approvals/{rec_id}/approve",
        json={"operator_name": "qa-lead", "comment": "Looks safe."},
    )
    assert approve.status_code == 200
    assert approve.json()["remediation"]["status"] == "succeeded"
    assert approve.json()["report_status"] == "resolved"

    audits = api_client.get("/api/history/audit-logs")
    assert audits.status_code == 200
    assert len(audits.json()) >= 2
