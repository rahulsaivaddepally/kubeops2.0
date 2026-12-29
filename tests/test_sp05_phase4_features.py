"""Tests for SP-05 Phase 4: pgvector RAG guides, gated HPA advice, read-only MCP, and AC-03 denial."""

from unittest.mock import MagicMock

from app.agents.capacity_agent import CapacityAgent
from app.agents.diagnostics_agent import DiagnosticsAgent
from app.config import Settings
from app.database import session as db_session_mod
from app.database.models import ApprovalRecord, DiagnosticReport, Recommendation
from app.kubernetes.cluster_client import KubernetesClusterClient, reset_mock_cluster
from app.mcp.readonly_server import ReadOnlyMCPServer
from app.rag.retriever import LocalHashEmbeddings, TroubleshootingRetriever, load_local_guides
from app.security.policy_engine import PolicyEngine
from app.security.rbac import RBACGuard
from app.security.remediation_executor import RemediationExecutor
from app.services.prometheus_service import PrometheusService


def test_rag_guides_sync_to_db_and_retrieve_correct_guide(tmp_path, monkeypatch):
    from app.config import get_settings

    db_url = f"sqlite:///{(tmp_path / 'rag.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    get_settings.cache_clear()
    db_session_mod.reconfigure_engine(db_url)
    db_session_mod.init_db()

    guides = load_local_guides()
    ids = {g["guide_id"] for g in guides}
    assert {"crashloopbackoff", "imagepullbackoff", "pending", "oomkilled", "readiness_probe_failed"} <= ids

    retriever = TroubleshootingRetriever(embeddings=LocalHashEmbeddings())
    db = db_session_mod.SessionLocal()
    try:
        synced = retriever.sync_to_db(db)
        assert synced >= 5
    finally:
        db.close()

    # Verify each fault query retrieves its matching troubleshooting guide
    expected_map = {
        "CrashLoopBackOff container repeatedly exits exit code 1": "crashloopbackoff",
        "ImagePullBackOff manifest unknown pull image": "imagepullbackoff",
        "Pending FailedScheduling nodeSelector unbound PVC": "pending",
        "OOMKilled exceeded memory limit exit 137": "oomkilled",
        "ReadinessProbeFailed readiness probe 503 not ready": "readiness_probe_failed",
    }
    for query, expected_id in expected_map.items():
        top = retriever.retrieve(query, top_k=1)[0]
        assert top["guide_id"] == expected_id, f"Expected {expected_id} for '{query}', got {top['guide_id']}"

    # Verify DiagnosticsAgent cites the guide in every incident's evidence
    reset_mock_cluster()
    settings = Settings(k8s_mode="mock", readonly_namespaces="dev-team")
    client = KubernetesClusterClient(settings=settings, rbac=RBACGuard(settings))
    discovery = {
        "namespace": "dev-team",
        "pods": client.list_pods("dev-team"),
        "events": client.list_events("dev-team"),
        "pod_logs": {p["name"]: client.get_pod_logs("dev-team", p["name"]) for p in client.list_pods("dev-team")},
    }
    incidents = DiagnosticsAgent(retriever=retriever).run(discovery)["incidents"]
    assert len(incidents) == 4
    for inc in incidents:
        assert inc["cited_guide"] is not None
        assert any(ev["source"].startswith("guide:") for ev in inc["evidence"])


def test_hpa_advice_gated_on_metrics_server_and_cpu_requests():
    settings = Settings(k8s_mode="mock", max_replicas=4)
    fake_client = MagicMock()
    fake_client.settings = settings
    fake_prom = MagicMock(spec=PrometheusService)

    discovery = {
        "namespace": "dev-team",
        "pods": [
            {
                "name": "api-1",
                "deployment": "api",
                "containers": [{"name": "app", "resources": {"requests": {"cpu": "100m", "memory": "128Mi"}}}],
            }
        ],
    }

    # Case 1 (AC-04): No metrics source responding -> evidence unavailable, zero usage numbers
    fake_prom.get_namespace_pod_metrics.return_value = {"available": False, "source": "none", "pods": {}, "reason": "off"}
    fake_client.get_metrics_server_pods.return_value = {"available": False, "source": "none", "pods": {}, "reason": "off"}
    out = CapacityAgent(fake_client, fake_prom).run(discovery, {"incidents": []})
    hpa = out["hpa_recommendations"][0]
    assert hpa["available"] is False
    assert hpa["status"] == "evidence_unavailable"
    assert hpa["usage_numbers"] is None
    assert hpa["manifest"] is None

    # Case 2: Prometheus ONLY (no metrics-server) -> still refuses standard CPU HPA!
    fake_prom.get_namespace_pod_metrics.return_value = {
        "available": True, "source": "prometheus", "pods": {"api-1": {"cpu_millicores": 80, "memory_mi": 100}}, "reason": "ok"
    }
    out = CapacityAgent(fake_client, fake_prom).run(discovery, {"incidents": []})
    hpa = out["hpa_recommendations"][0]
    assert hpa["available"] is False
    assert "prometheus alone" in hpa["reason"].lower()
    assert hpa["manifest"] is None

    # Case 3: metrics-server available, missing CPU request -> refuses HPA
    fake_client.get_metrics_server_pods.return_value = {
        "available": True, "source": "metrics-server", "pods": {"api-1": {"cpu_millicores": 80, "memory_mi": 100}}, "reason": "ok"
    }
    no_req_discovery = {
        "namespace": "dev-team",
        "pods": [{"name": "api-1", "deployment": "api", "containers": [{"name": "app", "resources": {"requests": {}}}]}],
    }
    out = CapacityAgent(fake_client, fake_prom).run(no_req_discovery, {"incidents": []})
    hpa = out["hpa_recommendations"][0]
    assert hpa["available"] is False
    assert hpa["status"] == "missing_cpu_request"

    # Case 4: metrics-server available AND CPU request present -> advisory autoscaling/v2 HPA
    out = CapacityAgent(fake_client, fake_prom).run(discovery, {"incidents": []})
    hpa = out["hpa_recommendations"][0]
    assert hpa["available"] is True
    assert hpa["action"] == "advisory_only"
    assert hpa["manifest"]["apiVersion"] == "autoscaling/v2"
    assert hpa["manifest"]["kind"] == "HorizontalPodAutoscaler"
    assert hpa["manifest"]["spec"]["maxReplicas"] == 4


def test_readonly_mcp_server_enforces_namespace_rbac_and_no_write_tools():
    reset_mock_cluster()
    settings = Settings(k8s_mode="mock", readonly_namespaces="dev-team", allowed_namespaces="dev-team")
    mcp = ReadOnlyMCPServer(settings=settings)

    tools_resp = mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
    assert tool_names == {"list_namespaces", "list_deployments", "list_pods", "list_events", "get_pod_logs"}
    for forbidden in ("patch_deployment", "delete_pod", "apply_manifest", "exec_pod"):
        assert forbidden not in tool_names

    ok_resp = mcp.handle_request(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "list_pods", "arguments": {"namespace": "dev-team"}}}
    )
    assert ok_resp["result"]["isError"] is False

    denied_resp = mcp.handle_request(
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_pods", "arguments": {"namespace": "kube-system"}}}
    )
    assert denied_resp["result"]["isError"] is True

    write_resp = mcp.handle_request(
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "patch_deployment", "arguments": {"namespace": "dev-team"}}}
    )
    assert write_resp["result"]["isError"] is True


def test_ac03_cross_namespace_write_denied_leaves_test_team_unchanged(tmp_path, monkeypatch):
    from app.config import get_settings

    db_url = f"sqlite:///{(tmp_path / 'ac03.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    get_settings.cache_clear()
    db_session_mod.reconfigure_engine(db_url)
    db_session_mod.init_db()
    reset_mock_cluster()

    settings = Settings(k8s_mode="mock", readonly_namespaces="dev-team,test-team", allowed_namespaces="dev-team")
    rbac = RBACGuard(settings)
    client = KubernetesClusterClient(settings=settings, rbac=rbac)
    before = client.get_deployment_manifest("test-team", "protected-billing-api")

    db = db_session_mod.SessionLocal()
    try:
        report = DiagnosticReport(
            thread_id="ac03-thread",
            namespace="test-team",
            requested_by="tester",
            status="awaiting_approval",
            data_source="mock",
            ai_provider="mock",
            summary="AC-03 denial test",
            state_snapshot={},
        )
        db.add(report)
        db.flush()
        rec = Recommendation(
            report_id=report.id,
            namespace="test-team",
            resource_kind="Deployment",
            resource_name="protected-billing-api",
            summary="Unauthorized scale test",
            old_yaml="kind: Deployment",
            proposed_yaml="kind: Deployment",
            patch_json={"spec": {"replicas": 3}},
            policy_passed=False,
            approval_status="approved",
        )
        db.add(rec)
        db.flush()
        db.add(ApprovalRecord(recommendation_id=rec.id, operator_name="tester", decision="approved", comment="neg test"))
        db.commit()

        result = RemediationExecutor(cluster_client=client, rbac=rbac, policy=PolicyEngine(settings, rbac)).execute_approved_recommendation(
            db=db, recommendation=rec, actor="ac03-test"
        )
        assert result["status"] == "denied"
        after = client.get_deployment_manifest("test-team", "protected-billing-api")
        assert after == before
    finally:
        db.close()
