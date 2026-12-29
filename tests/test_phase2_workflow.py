"""Phase 2 regression tests: workflow and data correctness bugs.

Every test reproduces a Phase 2 bug and should FAIL before fixes are applied,
then PASS once fixes are implemented.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.agents.diagnostics_agent import DiagnosticsAgent
from app.agents.verification_agent import VerificationAgent
from app.database.models import (
    AuditLog,
    DiagnosticReport,
    Recommendation,
    RemediationRecord,
    VerificationRecord,
)
from app.kubernetes.cluster_client import KubernetesClusterClient, reset_mock_cluster
from app.orchestrator.workflow import OperationsWorkflowOrchestrator
from app.services.audit_service import record_audit_event
from app.services.llm_service import LLMService


# --- 2.1: Approving 1 of 4 recommendations must NOT mark report `resolved` ---

def test_report_stays_awaiting_approval_when_only_one_of_four_approved(test_settings, mock_client, db_session):
    orch = OperationsWorkflowOrchestrator(settings=test_settings, cluster_client=mock_client)
    report = orch.run_diagnosis(db=db_session, namespace="dev-team", requested_by="alice")
    recs = db_session.query(Recommendation).filter_by(report_id=report.id).order_by(Recommendation.id).all()
    assert len(recs) == 4

    outcome = orch.approve_and_resume(db=db_session, recommendation_id=recs[0].id, operator_name="alice")
    assert outcome["remediation"]["status"] == "succeeded"
    assert outcome["report_status"] == "awaiting_approval"


# --- 2.2: Approving 1 then rejecting the rest must mark report `partially_resolved` ---

def test_report_is_partially_resolved_when_one_approved_and_rest_rejected(test_settings, mock_client, db_session):
    orch = OperationsWorkflowOrchestrator(settings=test_settings, cluster_client=mock_client)
    report = orch.run_diagnosis(db=db_session, namespace="dev-team", requested_by="alice")
    recs = db_session.query(Recommendation).filter_by(report_id=report.id).order_by(Recommendation.id).all()
    assert len(recs) == 4

    orch.approve_and_resume(db=db_session, recommendation_id=recs[0].id, operator_name="alice")
    for rec in recs[1:]:
        orch.reject_recommendation(db=db_session, recommendation_id=rec.id, operator_name="alice", comment="skip")

    db_session.refresh(report)
    assert report.status == "partially_resolved"


# --- 2.3: Failed patch reports `remediation_failed` with real error & allows retry needing new approval ---

def test_failed_patch_sets_remediation_failed_with_error_and_allows_retry(test_settings, mock_client, db_session):
    orch = OperationsWorkflowOrchestrator(settings=test_settings, cluster_client=mock_client)
    report = orch.run_diagnosis(
        db=db_session, namespace="dev-team", target_deployment="imagepull-demo", requested_by="alice"
    )
    rec = db_session.query(Recommendation).filter_by(report_id=report.id).first()

    original_patch = mock_client.patch_deployment

    def _boom(namespace, name, patch_body):
        raise RuntimeError("API server timeout during strategic patch")

    mock_client.patch_deployment = _boom
    outcome = orch.approve_and_resume(db=db_session, recommendation_id=rec.id, operator_name="alice")

    assert outcome["remediation"]["status"] == "failed"
    assert outcome["report_status"] == "remediation_failed"
    assert "API server timeout" in outcome["final_report"]

    # Must allow a retry that requires a brand-new explicit human approval
    db_session.refresh(rec)
    assert rec.approval_status == "pending"

    mock_client.patch_deployment = original_patch
    retry = orch.approve_and_resume(db=db_session, recommendation_id=rec.id, operator_name="bob", comment="retry")
    assert retry["remediation"]["status"] == "succeeded"
    assert retry["report_status"] == "resolved"


# --- 2.4: state_snapshot accumulates remediation_results across multiple approvals ---

def test_state_snapshot_accumulates_remediation_results(test_settings, mock_client, db_session):
    orch = OperationsWorkflowOrchestrator(settings=test_settings, cluster_client=mock_client)
    report = orch.run_diagnosis(db=db_session, namespace="dev-team", requested_by="alice")
    recs = db_session.query(Recommendation).filter_by(report_id=report.id).order_by(Recommendation.id).all()

    orch.approve_and_resume(db=db_session, recommendation_id=recs[0].id, operator_name="alice")
    orch.approve_and_resume(db=db_session, recommendation_id=recs[1].id, operator_name="alice")

    db_session.refresh(report)
    accumulated = report.state_snapshot.get("remediation_results", [])
    assert len(accumulated) == 2
    assert {r["recommendation_id"] for r in accumulated} == {recs[0].id, recs[1].id}


# --- 2.5: Running diagnosis twice supersedes older pending recommendations ---

def test_redoing_diagnosis_supersedes_older_pending_recommendations(test_settings, mock_client, db_session):
    orch = OperationsWorkflowOrchestrator(settings=test_settings, cluster_client=mock_client)
    first = orch.run_diagnosis(db=db_session, namespace="dev-team", requested_by="alice")
    second = orch.run_diagnosis(db=db_session, namespace="dev-team", requested_by="alice")

    old_recs = db_session.query(Recommendation).filter_by(report_id=first.id).all()
    new_recs = db_session.query(Recommendation).filter_by(report_id=second.id).all()
    assert len(old_recs) == 4
    assert len(new_recs) == 4
    assert all(r.approval_status == "superseded" for r in old_recs)
    assert all(r.approval_status == "pending" for r in new_recs)


# --- 2.6: Non-existent target_deployment returns 404 ---

def test_diagnose_nonexistent_target_deployment_returns_404(tmp_path):
    import os

    db_url = f"sqlite:///{(tmp_path / 'p2_api.db').as_posix()}"
    os.environ["DATABASE_URL"] = db_url
    os.environ["K8S_MODE"] = "mock"
    os.environ["AI_PROVIDER"] = "mock"
    os.environ["ALLOWED_NAMESPACES"] = "dev-team"
    os.environ["READONLY_NAMESPACES"] = "dev-team,test-team,default"
    os.environ["AUTO_MONITOR_ENABLED"] = "false"

    from app.config import get_settings
    from app.api.deps import get_orchestrator
    from app.database import session as db_session_module
    from app.main import app

    get_settings.cache_clear()
    get_orchestrator.cache_clear()
    db_session_module.reconfigure_engine(db_url)
    reset_mock_cluster()

    with TestClient(app) as client:
        resp = client.post(
            "/api/workflows/diagnose",
            json={"namespace": "dev-team", "target_deployment": "does-not-exist", "requested_by": "qa"},
        )
        assert resp.status_code == 404


# --- 2.7: Conditional atomic claim prevents double approve/reject ---

def test_conditional_approve_prevents_double_execution(test_settings, mock_client, db_session):
    orch = OperationsWorkflowOrchestrator(settings=test_settings, cluster_client=mock_client)
    report = orch.run_diagnosis(
        db=db_session, namespace="dev-team", target_deployment="imagepull-demo", requested_by="alice"
    )
    rec = db_session.query(Recommendation).filter_by(report_id=report.id).first()

    # Simulate a concurrent worker claiming the row between SELECT check and UPDATE
    orig_get_op = orch._get_or_create_operator

    def _race_get_op(session, username):
        session.execute(
            Recommendation.__table__.update()
            .where(Recommendation.id == rec.id)
            .values(approval_status="approved")
        )
        session.commit()
        return orig_get_op(session, username)

    orch._get_or_create_operator = _race_get_op
    with pytest.raises(ValueError, match="no longer pending|already|cannot be approved"):
        orch.approve_and_resume(db=db_session, recommendation_id=rec.id, operator_name="alice")

    assert db_session.query(RemediationRecord).filter_by(recommendation_id=rec.id).count() == 0


# --- 2.8: VerificationAgent polls until rollout ready and ignores terminating pods ---

def test_verification_polls_until_ready_and_ignores_terminating_pods():
    class _PollingClient:
        def __init__(self):
            self.calls = 0
            self.settings = SimpleNamespace(verification_timeout_seconds=2)

        def list_deployments(self, _ns):
            self.calls += 1
            ready = 1 if self.calls >= 2 else 0
            return [{"name": "api", "replicas": 1, "ready_replicas": ready, "observed_generation": 2, "generation": 2}]

        def list_pods(self, _ns):
            if self.calls < 2:
                return [
                    {"name": "api-old", "deployment": "api", "phase": "Running", "ready": False, "restarts": 3, "terminating": True},
                    {"name": "api-new", "deployment": "api", "phase": "Pending", "ready": False, "restarts": 0, "terminating": False},
                ]
            return [
                {"name": "api-old", "deployment": "api", "phase": "Running", "ready": False, "restarts": 3, "terminating": True},
                {"name": "api-new", "deployment": "api", "phase": "Running", "ready": True, "restarts": 0, "terminating": False},
            ]

        def list_services(self, _ns):
            return []

    agent = VerificationAgent(_PollingClient(), timeout_seconds=2.0, poll_interval_seconds=0.01)
    result = agent.run(namespace="dev-team", deployment_names=["api"])

    assert result["all_resolved"] is True
    assert result["verifications"][0]["resolved"] is True
    assert len(result["verifications"][0]["pods_status"]) == 1
    assert result["verifications"][0]["pods_status"][0]["name"] == "api-new"


# --- 2.9: Long health_check_status, executed_by, and audit actor never overflow ---

def test_long_health_check_status_and_actor_fit_column_limits(db_session):
    from app.database.models import VerificationRecord as VR, RemediationRecord as RR, AuditLog as AL

    assert VR.__table__.c.health_check_status.type.length >= 255
    assert RR.__table__.c.executed_by.type.length >= 255
    assert AL.__table__.c.actor.type.length >= 255

    report = DiagnosticReport(thread_id="t-len", namespace="dev-team", status="resolved", state_snapshot={})
    db_session.add(report)
    db_session.flush()

    long_health = "unreachable (" + "x" * 300 + ")"
    v = VerificationRecord(
        report_id=report.id,
        namespace="dev-team",
        deployment_name="api",
        health_check_status=long_health[:255],
    )
    db_session.add(v)
    long_actor = "executor(approved_by=" + "a" * 120 + ")"
    log = record_audit_event(db_session, long_actor, "test", "Deployment", "api", "dev-team", "success")
    assert len(log.actor) >= 140


# --- 2.10: Diagnostics does NOT flag healthy recovered pod or plain exit 137 as OOMKilled ---

def test_diagnostics_does_not_flag_healthy_pod_with_past_oom_or_plain_exit_137(test_settings):
    discovery = {
        "namespace": "dev-team",
        "pods": [
            {
                "name": "healthy-after-oom",
                "deployment": "api-a",
                "phase": "Running",
                "ready": True,
                "restarts": 1,
                "containers": [
                    {
                        "name": "app",
                        "image": "myorg/api:1.0",
                        "ready": True,
                        "state": "running",
                        "reason": "Running",
                        "restart_count": 1,
                        "last_terminated": {"reason": "OOMKilled", "exit_code": 137},
                        "resources": {"limits": {"memory": "512Mi"}},
                    }
                ],
            },
            {
                "name": "sigkill-exit-137",
                "deployment": "api-b",
                "phase": "Running",
                "ready": False,
                "restarts": 3,
                "containers": [
                    {
                        "name": "app",
                        "image": "myorg/api:1.0",
                        "ready": False,
                        "state": "waiting",
                        "reason": "CrashLoopBackOff",
                        "restart_count": 3,
                        "last_terminated": {"reason": "Error", "exit_code": 137},
                        "resources": {"limits": {"memory": "512Mi"}},
                    }
                ],
            },
        ],
        "events": [],
        "pod_logs": {},
    }
    diagnostics = DiagnosticsAgent(LLMService(test_settings)).run(discovery)
    by_dep = {i["deployment_name"]: i for i in diagnostics["incidents"]}
    assert "api-a" not in by_dep
    assert by_dep["api-b"]["failure_type"] == "CrashLoopBackOff"


# --- 2.11: KubernetesClusterClient resolves Deployment via ownerReferences (Pod -> ReplicaSet -> Deployment) ---

def test_cluster_client_resolves_deployment_via_owner_references(test_settings):
    client = KubernetesClusterClient.__new__(KubernetesClusterClient)
    client.settings = test_settings
    client.rbac = MagicMock()
    client.rbac.can_discover.return_value = SimpleNamespace(allowed=True, reason="ok")
    client.is_mock = False

    rs_obj = SimpleNamespace(
        metadata=SimpleNamespace(
            name="checkout-7f9b8c6d5",
            owner_references=[SimpleNamespace(kind="Deployment", name="real-checkout-deployment")],
        )
    )
    pod_obj = SimpleNamespace(
        metadata=SimpleNamespace(
            name="checkout-7f9b8c6d5-xyz",
            namespace="dev-team",
            labels={"app": "misleading-label"},
            owner_references=[SimpleNamespace(kind="ReplicaSet", name="checkout-7f9b8c6d5")],
            creation_timestamp=None,
            deletion_timestamp=None,
        ),
        spec=SimpleNamespace(containers=[], node_name="node-1"),
        status=SimpleNamespace(phase="Running", container_statuses=[]),
    )

    client._core_api = MagicMock()
    client._core_api.list_namespaced_pod.return_value = SimpleNamespace(items=[pod_obj])
    client._apps_api = MagicMock()
    client._apps_api.list_namespaced_replica_set.return_value = SimpleNamespace(items=[rs_obj])

    pods = client.list_pods("dev-team")
    assert len(pods) == 1
    assert pods[0]["deployment"] == "real-checkout-deployment"
