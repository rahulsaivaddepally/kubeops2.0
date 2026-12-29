"""Regression tests for SP-05 Phase 2 (all 7 known bugs)."""

import time
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from app.agents.diagnostics_agent import DiagnosticsAgent
from app.agents.verification_agent import VerificationAgent
from app.api import deps
from app.config import Settings, get_settings
from app.database import session as db_session_mod
from app.kubernetes.cluster_client import KubernetesClusterClient, _MOCK_STATE, reset_mock_cluster
from app.main import app
from app.orchestrator.workflow import OperationsWorkflowOrchestrator
from app.security.rbac import RBACGuard
from app.services.auto_monitor import AutoMonitorService


def _setup_mock_api_env(tmp_path, monkeypatch):
    db_url = f"sqlite:///{(tmp_path / 'p2.db').as_posix()}"
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("K8S_MODE", "mock")
    monkeypatch.setenv("AI_PROVIDER", "mock")
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("READONLY_NAMESPACES", "dev-team,test-team")
    monkeypatch.setenv("ALLOWED_NAMESPACES", "dev-team")
    monkeypatch.setenv("REMEDIATION_ENABLED", "true")
    monkeypatch.setenv("API_AUTH_TOKEN", "p2-token")
    monkeypatch.setenv("AUTO_MONITOR_ENABLED", "false")
    get_settings.cache_clear()
    deps.get_orchestrator.cache_clear()
    deps.get_auto_monitor.cache_clear()
    deps.get_eks_connector.cache_clear()
    db_session_mod.reconfigure_engine(db_url)
    reset_mock_cluster()
    return {"X-API-Token": "p2-token"}


# --- Bug 1: K8s API failure must NOT report healthy with 0 pods ---

def test_overview_reports_unknown_or_degraded_when_k8s_api_fails(tmp_path, monkeypatch):
    headers = _setup_mock_api_env(tmp_path, monkeypatch)
    with TestClient(app) as tc:
        orch = deps.get_orchestrator()
        monkeypatch.setattr(orch.cluster_client, "list_namespaces", MagicMock(side_effect=RuntimeError("API unreachable")))
        resp = tc.get("/api/cluster/overview", headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["cluster_health"] == "unknown"
        assert body["api_available"] is False
        assert body["api_errors"]

    # Namespace-level failure -> unknown (when all fail) and degraded (monitor)
    with TestClient(app) as tc:
        orch = deps.get_orchestrator()
        monkeypatch.setattr(orch.cluster_client, "list_pods", MagicMock(side_effect=RuntimeError("connection refused")))
        resp = tc.get("/api/cluster/overview", headers=headers)
        assert resp.status_code == 200
        assert resp.json()["cluster_health"] in ("unknown", "degraded")
        assert resp.json()["api_available"] is False

        monitor = AutoMonitorService(orchestrator=orch, settings=get_settings(), session_factory=db_session_mod.SessionLocal)
        scan = monitor.scan_once(force=True)
        assert scan["api_available"] is False
        assert scan["cluster_health"] in ("unknown", "degraded")

        diag = tc.post("/api/workflows/diagnose", json={"namespace": "dev-team"}, headers=headers)
        assert diag.status_code == 201
        assert diag.json()["status"] == "api_unavailable"


# --- Bug 2: 503 from /health must NOT yield RECOVERY CONFIRMED ---

def test_verification_agent_fails_when_service_health_returns_503():
    fake_client = MagicMock()
    fake_client.is_mock = False
    fake_client.settings = SimpleNamespace(verification_timeout_seconds=1)
    fake_client.list_deployments.return_value = [
        {"name": "api", "replicas": 1, "ready_replicas": 1, "generation": 2, "observed_generation": 2}
    ]
    fake_client.list_pods.return_value = [
        {"name": "api-1", "deployment": "api", "phase": "Running", "ready": True, "restarts": 0, "terminating": False, "node": "n1"}
    ]
    fake_client.list_services.return_value = [{"name": "api", "ports": [5000]}]
    fake_client.check_service_health.return_value = "unhealthy (503)"

    result = VerificationAgent(fake_client, timeout_seconds=0.05, poll_interval_seconds=0.01).run("dev-team", ["api"])
    assert result["all_resolved"] is False
    ver = result["verifications"][0]
    assert ver["resolved"] is False
    assert ver["endpoint_healthy"] is False
    assert "RECOVERY INCOMPLETE" in ver["recovery_report"]
    assert "503" in ver["recovery_report"]


# --- Bug 3: Default timeout is 180s and async verification polls cleanly ---

def test_verification_timeout_default_180_and_async_polling(tmp_path, monkeypatch):
    assert Settings().verification_timeout_seconds == 180
    headers = _setup_mock_api_env(tmp_path, monkeypatch)
    with TestClient(app) as tc:
        diag = tc.post(
            "/api/workflows/diagnose",
            json={"namespace": "dev-team", "target_deployment": "crashloop-demo"},
            headers=headers,
        )
        assert diag.status_code == 201
        report_id = diag.json()["id"]
        rec_id = diag.json()["recommendations"][0]["id"]

        approve = tc.post(
            f"/api/approvals/{rec_id}/approve?async_verify=true",
            json={"operator_name": "qa-lead", "comment": "async check"},
            headers=headers,
        )
        assert approve.status_code == 200
        assert approve.json()["verification_state"] == "verifying"

        # Poll until background thread completes
        deadline = time.monotonic() + 5.0
        poll_body = {}
        while time.monotonic() < deadline:
            poll = tc.get(f"/api/workflows/{report_id}/verification", headers=headers)
            assert poll.status_code == 200
            poll_body = poll.json()
            if poll_body["verification_state"] == "completed":
                break
            time.sleep(0.05)

        assert poll_body["verification_state"] == "completed"
        assert poll_body["report_status"] == "resolved"
        assert len(poll_body["verifications"]) == 1
        assert "SIMULATED" in poll_body["verifications"][0]["recovery_report"]


# --- Bug 4: Pending derives cause from FailedScheduling (PVC, taint, or abstain) ---

def test_pending_diagnoses_unbound_pvc_and_abstains_when_unclear():
    agent = DiagnosticsAgent()
    pvc_discovery = {
        "namespace": "dev-team",
        "pods": [
            {
                "name": "db-0",
                "deployment": "db",
                "phase": "Pending",
                "node": "",
                "ready": False,
                "restarts": 0,
                "containers": [{"name": "postgres", "ready": False, "state": "waiting", "resources": {}}],
            }
        ],
        "events": [
            {
                "involved_object": "db-0",
                "type": "Warning",
                "reason": "FailedScheduling",
                "message": "0/2 nodes are available: pod has unbound immediate PersistentVolumeClaims.",
            }
        ],
        "pod_logs": {},
    }
    pvc_out = agent.run(pvc_discovery)["incidents"][0]
    assert pvc_out["failure_type"] == "Pending"
    assert "persistentvolumeclaim" in pvc_out["root_cause"].lower()
    assert "nodeselector" not in pvc_out["root_cause"].lower()
    assert pvc_out["abstained"] is False

    # Unclear Pending with no FailedScheduling events -> abstain
    unknown_discovery = {
        "namespace": "dev-team",
        "pods": pvc_discovery["pods"],
        "events": [],
        "pod_logs": {},
    }
    unk_out = agent.run(unknown_discovery)["incidents"][0]
    assert unk_out["abstained"] is True
    assert unk_out["confidence"] == "low"
    assert "abstain" in unk_out["root_cause"].lower()


# --- Bug 5: Running pod with ready=False (failing readiness probe) is detected ---

def test_detects_running_unready_readiness_probe_failure():
    agent = DiagnosticsAgent()
    discovery = {
        "namespace": "dev-team",
        "pods": [
            {
                "name": "api-ready-fail-xyz",
                "deployment": "api-ready-fail",
                "phase": "Running",
                "node": "worker-1",
                "ready": False,
                "restarts": 0,
                "containers": [
                    {
                        "name": "api",
                        "ready": False,
                        "state": "running",
                        "reason": "",
                        "restart_count": 0,
                        "resources": {},
                    }
                ],
            }
        ],
        "events": [
            {
                "involved_object": "api-ready-fail-xyz",
                "type": "Warning",
                "reason": "Unhealthy",
                "message": "Readiness probe failed: HTTP probe failed with statuscode: 503",
            }
        ],
        "pod_logs": {},
    }
    incidents = agent.run(discovery)["incidents"]
    assert len(incidents) == 1
    assert incidents[0]["failure_type"] == "ReadinessProbeFailed"
    assert incidents[0]["confidence"] == "high"
    assert "503" in incidents[0]["root_cause"]


# --- Bug 6: CrashLoopBackOff cites logs/probe events with confidence or abstains ---

def test_crashloop_uses_logs_and_abstains_without_evidence():
    agent = DiagnosticsAgent()
    with_logs = {
        "namespace": "dev-team",
        "pods": [
            {
                "name": "svc-1",
                "deployment": "svc",
                "phase": "Running",
                "node": "worker-1",
                "ready": False,
                "restarts": 5,
                "containers": [
                    {
                        "name": "app",
                        "ready": False,
                        "state": "waiting",
                        "reason": "CrashLoopBackOff",
                        "restart_count": 5,
                        "last_terminated": {"reason": "Error", "exit_code": 1, "message": ""},
                        "resources": {},
                    }
                ],
            }
        ],
        "events": [],
        "pod_logs": {"svc-1": "ERROR: Connection refused to postgres:5432"},
    }
    inc = agent.run(with_logs)["incidents"][0]
    assert inc["confidence"] == "high"
    assert inc["abstained"] is False
    assert "connection" in inc["root_cause"].lower()

    no_evidence = dict(with_logs, pod_logs={"svc-1": ""})
    inc2 = agent.run(no_evidence)["incidents"][0]
    assert inc2["abstained"] is True
    assert inc2["confidence"] == "low"
    assert "symptom" in inc2["root_cause"].lower()


# --- Bug 7: Mock mode simulates failure on nonexistent image & labels simulated ---

def test_mock_mode_fails_for_nonexistent_image():
    reset_mock_cluster()
    settings = Settings(k8s_mode="mock", readonly_namespaces="dev-team", allowed_namespaces="dev-team")
    client = KubernetesClusterClient(settings=settings, rbac=RBACGuard(settings))
    client.patch_deployment(
        namespace="dev-team",
        name="imagepull-demo",
        patch_body={"spec": {"template": {"spec": {"containers": [{"name": "web", "image": "myorg/app:does-not-exist"}]}}}},
    )
    pods = [p for p in client.list_pods("dev-team") if p["deployment"] == "imagepull-demo"]
    assert pods[0]["ready"] is False
    assert pods[0]["containers"][0]["reason"] == "ImagePullBackOff"

    ver = VerificationAgent(client, timeout_seconds=0.05, poll_interval_seconds=0.01).run("dev-team", ["imagepull-demo"])
    assert ver["all_resolved"] is False
    assert ver["verifications"][0]["simulated"] is True
    assert "SIMULATED" in ver["verifications"][0]["recovery_report"]
