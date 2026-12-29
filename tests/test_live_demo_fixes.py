"""Regression tests for live-EKS Pending scheduling and operator ImagePull override."""

from fastapi.testclient import TestClient

from app.agents.manifest_agent import ManifestAgent
from app.agents.policy_agent import PolicyAgent
from app.api import deps
from app.config import Settings
from app.database.models import DetectedIncident, DiagnosticReport, Recommendation
from app.database.session import get_db, init_db, reconfigure_engine
from app.kubernetes.cluster_client import KubernetesClusterClient, reset_mock_cluster
from app.main import app
from app.orchestrator.workflow import OperationsWorkflowOrchestrator
from app.security.policy_engine import PolicyEngine
from app.security.rbac import RBACGuard


def test_pending_nodeselector_only_event_still_produces_policy_compliant_patch():
    """On real EKS, kube-scheduler may stop at nodeSelector before reporting Insufficient cpu/memory."""
    settings = Settings(
        k8s_mode="mock",
        readonly_namespaces="dev-team",
        allowed_namespaces="dev-team",
        remediation_enabled=True,
        max_cpu_limit_millicores=2000,
        max_memory_limit_mi=2048,
    )
    manifest = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "pending-demo", "namespace": "dev-team"},
        "spec": {
            "replicas": 1,
            "selector": {"matchLabels": {"app": "pending-demo"}},
            "template": {
                "metadata": {"labels": {"app": "pending-demo"}},
                "spec": {
                    "nodeSelector": {"nonexistent-gpu-node": "ultra-rare"},
                    "securityContext": {"runAsNonRoot": True, "runAsUser": 1000},
                    "containers": [
                        {
                            "name": "worker",
                            "image": "python:3.12-slim",
                            "resources": {
                                "requests": {"cpu": "64", "memory": "256Gi"},
                                "limits": {"cpu": "64", "memory": "256Gi"},
                            },
                            "securityContext": {"allowPrivilegeEscalation": False, "privileged": False},
                        }
                    ],
                },
            },
        },
    }
    discovery = {
        "namespace": "dev-team",
        "is_mock": False,
        "manifests": {"pending-demo": manifest},
        "events": [
            {
                "involved_object": "pending-demo-abc",
                "type": "Warning",
                "reason": "FailedScheduling",
                "message": "0/2 nodes are available: 2 node(s) didn't match Pod's node affinity/selector.",
            }
        ],
    }
    diagnostics = {
        "incidents": [
            {
                "namespace": "dev-team",
                "deployment_name": "pending-demo",
                "pod_name": "pending-demo-abc",
                "container_name": "worker",
                "failure_type": "Pending",
                "severity": "high",
                "root_cause": "Node selector mismatch",
                "evidence": [
                    {
                        "source": "event:FailedScheduling",
                        "detail": "0/2 nodes are available: 2 node(s) didn't match Pod's node affinity/selector.",
                    }
                ],
            }
        ]
    }
    capacity = {"pod_analyses": []}

    manifest_out = ManifestAgent(settings=settings).run(discovery, diagnostics, capacity)
    assert len(manifest_out["proposals"]) == 1
    assert len(manifest_out["manual_actions"]) == 0

    policy_out = PolicyAgent(PolicyEngine(settings=settings, rbac=RBACGuard(settings))).run(manifest_out)
    validated = policy_out["validated_proposals"][0]
    assert validated["policy_passed"] is True, f"Unexpected violations: {validated['policy_violations']}"
    assert "nodeSelector" in validated["patch_json"]["spec"]["template"]["spec"]
    assert validated["patch_json"]["spec"]["template"]["spec"]["nodeSelector"] is None
    patched_res = validated["patch_json"]["spec"]["template"]["spec"]["containers"][0]["resources"]
    assert patched_res["limits"]["cpu"] == "300m"
    assert patched_res["limits"]["memory"] == "256Mi"


def test_operator_image_override_endpoint_validates_and_creates_approval(tmp_path, monkeypatch):
    """Operator can supply a verified image for ImagePullBackOff without AI guessing."""
    db_url = f"sqlite:///{(tmp_path / 'override.db').as_posix()}"
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("K8S_MODE", "mock")
    monkeypatch.setenv("AI_PROVIDER", "mock")
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("READONLY_NAMESPACES", "dev-team,test-team,default")
    monkeypatch.setenv("ALLOWED_NAMESPACES", "dev-team")
    monkeypatch.setenv("REMEDIATION_ENABLED", "true")
    monkeypatch.setenv("API_AUTH_TOKEN", "test-token-123")
    monkeypatch.setenv("AUTO_MONITOR_ENABLED", "false")

    from app.config import get_settings
    from app.database import session as db_session_mod

    get_settings.cache_clear()
    deps.get_orchestrator.cache_clear()
    deps.get_auto_monitor.cache_clear()
    deps.get_eks_connector.cache_clear()
    reconfigure_engine(db_url)
    reset_mock_cluster()

    headers = {"X-API-Token": "test-token-123"}
    with TestClient(app) as tc:
        db = db_session_mod.SessionLocal()
        try:
            report = DiagnosticReport(
                thread_id="ops-override-test",
                namespace="dev-team",
                requested_by="tester",
                status="manual_action_required",
                data_source="kubernetes",
                ai_provider="mock",
                summary="Manual action required for ImagePullBackOff.",
                state_snapshot={},
            )
            db.add(report)
            db.flush()

            inc = DetectedIncident(
                report_id=report.id,
                namespace="dev-team",
                deployment_name="imagepull-demo",
                pod_name="imagepull-demo-7c4d9f5b2-m4n8q",
                container_name="web",
                failure_type="ImagePullBackOff",
                severity="high",
                root_cause="Invalid image tag",
                evidence=[],
                status="open",
            )
            db.add(inc)
            db.commit()
            report_id = report.id
            incident_id = inc.id
        finally:
            db.close()

        # Reject shell metacharacters / invalid image refs
        bad_resp = tc.post(
            "/api/approvals/image-override",
            json={
                "report_id": report_id,
                "incident_id": incident_id,
                "new_image": "nginx; rm -rf /",
                "requested_by": "tester",
            },
            headers=headers,
        )
        assert bad_resp.status_code == 422

        # Valid operator-supplied image creates a pending policy-approved Recommendation
        ok_resp = tc.post(
            "/api/approvals/image-override",
            json={
                "report_id": report_id,
                "incident_id": incident_id,
                "new_image": "nginxinc/nginx-unprivileged:1.27-alpine",
                "requested_by": "tester",
            },
            headers=headers,
        )
        assert ok_resp.status_code == 201, ok_resp.text
        body = ok_resp.json()
        assert body["policy_passed"] is True
        assert body["approval_status"] == "pending"
        assert body["new_image"] == "nginxinc/nginx-unprivileged:1.27-alpine"
        assert body["report_status"] == "awaiting_approval"

        # Approve & verify recovery works end-to-end
        approve_resp = tc.post(
            f"/api/approvals/{body['recommendation_id']}/approve",
            json={"operator_name": "tester", "comment": "Verified image tag"},
            headers=headers,
        )
        assert approve_resp.status_code == 200, approve_resp.text
        assert approve_resp.json()["remediation"]["status"] == "succeeded"

        # Confirm DB holds Recommendation row
        check_db = db_session_mod.SessionLocal()
        try:
            rec = check_db.query(Recommendation).filter_by(id=body["recommendation_id"]).first()
            assert rec is not None and rec.approval_status == "approved"
        finally:
            check_db.close()
