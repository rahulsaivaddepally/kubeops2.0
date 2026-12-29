"""Tests for continuous background pod monitoring (never stops on errors, deduplicates reports)."""

import os

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.database.models import DiagnosticReport, Recommendation
from app.kubernetes.cluster_client import KubernetesClusterClient, reset_mock_cluster
from app.orchestrator.workflow import OperationsWorkflowOrchestrator
from app.security.rbac import RBACGuard


def test_monitor_survives_cluster_errors_and_keeps_running(test_settings, db_session):
    from app.services.auto_monitor import AutoMonitorService

    reset_mock_cluster()
    client = KubernetesClusterClient(settings=test_settings, rbac=RBACGuard(test_settings))
    orch = OperationsWorkflowOrchestrator(settings=test_settings, cluster_client=client)
    monitor = AutoMonitorService(
        orchestrator=orch,
        settings=test_settings,
        session_factory=lambda: db_session,
        close_session=False,
    )

    # First scan raises an error — monitor MUST NOT raise or stop
    orig_list_pods = client.list_pods

    def _boom(_ns):
        raise RuntimeError("Transient EKS API timeout")

    client.list_pods = _boom
    result_err = monitor.scan_once()
    assert result_err["errors"] >= 1
    status_err = monitor.get_status()
    assert status_err["running"] is True
    assert "Transient EKS API timeout" in status_err["last_error"]
    assert status_err["scan_count"] == 1

    # Second scan recovers cleanly — monitor kept running and catches all 4 failures
    client.list_pods = orig_list_pods
    result_ok = monitor.scan_once()
    assert result_ok["errors"] == 0
    assert result_ok["new_reports"] >= 1
    assert monitor.get_status()["scan_count"] == 2
    assert monitor.get_status()["last_error"] == ""
    assert monitor.get_status()["latest_namespaces"]["dev-team"]["failed_pods"] == 4


def test_monitor_deduplicates_repeated_scans_and_redetects_after_recovery(test_settings, db_session):
    from app.services.auto_monitor import AutoMonitorService

    reset_mock_cluster()
    client = KubernetesClusterClient(settings=test_settings, rbac=RBACGuard(test_settings))
    orch = OperationsWorkflowOrchestrator(settings=test_settings, cluster_client=client)
    monitor = AutoMonitorService(
        orchestrator=orch,
        settings=test_settings,
        session_factory=lambda: db_session,
        close_session=False,
    )

    # Scan 1: detects the 4 failing pods in dev-team and creates 1 report paused at human approval
    first = monitor.scan_once()
    assert first["new_reports"] == 1
    assert db_session.query(DiagnosticReport).count() == 1
    assert db_session.query(Recommendation).filter_by(approval_status="pending").count() == 4

    # Scan 2: exact same failures are still open -> NO duplicate report or pending approvals!
    second = monitor.scan_once()
    assert second["new_reports"] == 0
    assert db_session.query(DiagnosticReport).count() == 1
    assert db_session.query(Recommendation).filter_by(approval_status="pending").count() == 4

    # Approve & fix one failure -> monitor sees it healthy, clears its signature
    imagepull_rec = (
        db_session.query(Recommendation).filter_by(resource_name="imagepull-demo", approval_status="pending").first()
    )
    orch.approve_and_resume(db=db_session, recommendation_id=imagepull_rec.id, operator_name="alice")
    monitor.scan_once()
    assert "imagepull-demo" not in str(monitor.get_status()["active_signatures"])

    # If demo resets (imagepull-demo fails AGAIN), monitor detects it as a brand-new incident!
    reset_mock_cluster()
    after_reset = monitor.scan_once()
    assert after_reset["new_reports"] == 1


def test_monitor_pause_and_resume_respect_state(test_settings, db_session):
    from app.services.auto_monitor import AutoMonitorService

    reset_mock_cluster()
    client = KubernetesClusterClient(settings=test_settings, rbac=RBACGuard(test_settings))
    orch = OperationsWorkflowOrchestrator(settings=test_settings, cluster_client=client)
    monitor = AutoMonitorService(
        orchestrator=orch,
        settings=test_settings,
        session_factory=lambda: db_session,
        close_session=False,
    )

    monitor.pause()
    assert monitor.get_status()["paused"] is True
    skipped = monitor.scan_once(force=False)
    assert skipped["skipped"] is True

    # Forced scan works even while paused
    forced = monitor.scan_once(force=True)
    assert forced["skipped"] is False

    monitor.resume()
    assert monitor.get_status()["paused"] is False


def test_monitor_api_endpoints_require_token_and_return_status(tmp_path, monkeypatch):
    db_url = f"sqlite:///{(tmp_path / 'mon_api.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("K8S_MODE", "mock")
    monkeypatch.setenv("AI_PROVIDER", "mock")
    monkeypatch.setenv("API_AUTH_TOKEN", "mon-secret")
    monkeypatch.setenv("AUTO_MONITOR_ENABLED", "false")
    monkeypatch.setenv("ALLOWED_NAMESPACES", "dev-team")
    monkeypatch.setenv("READONLY_NAMESPACES", "dev-team,test-team")

    from app.api.deps import get_orchestrator
    from app.database import session as db_session_module
    from app.main import app

    get_settings.cache_clear()
    get_orchestrator.cache_clear()
    db_session_module.reconfigure_engine(db_url)
    reset_mock_cluster()

    headers = {"X-API-Token": "mon-secret"}
    with TestClient(app) as client:
        assert client.get("/api/monitor/status").status_code == 401
        st = client.get("/api/monitor/status", headers=headers)
        assert st.status_code == 200
        assert "scan_count" in st.json()

        scan = client.post("/api/monitor/scan-now", headers=headers)
        assert scan.status_code == 200
        assert scan.json()["errors"] == 0

        assert client.post("/api/monitor/pause", headers=headers).json()["paused"] is True
        assert client.post("/api/monitor/resume", headers=headers).json()["paused"] is False
