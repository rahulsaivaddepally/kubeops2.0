"""Regression tests for SP-05 Phase 3 safe remediation controls."""

from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from app.agents.manifest_agent import ManifestAgent
from app.agents.policy_agent import PolicyAgent
from app.api import deps
from app.config import Settings, get_settings
from app.database import session as db_session_mod
from app.database.models import ApprovalRecord, RemediationRecord
from app.kubernetes.cluster_client import KubernetesClusterClient, reset_mock_cluster
from app.main import app, validate_startup_security
from app.orchestrator.workflow import OperationsWorkflowOrchestrator
from app.security.policy_engine import PolicyEngine
from app.security.rbac import RBACGuard


def test_crashloop_abstains_when_logs_do_not_support_crash_flag():
    settings = Settings(k8s_mode="mock")
    manifest = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "crash-app", "namespace": "dev-team"},
        "spec": {
            "replicas": 1,
            "selector": {"matchLabels": {"app": "crash-app"}},
            "template": {
                "metadata": {"labels": {"app": "crash-app"}},
                "spec": {
                    "containers": [
                        {
                            "name": "app",
                            "image": "k8s-ops-sample-app:kind",
                            "env": [{"name": "CRASH_ON_START", "value": "true"}],
                            "resources": {"requests": {"cpu": "50m", "memory": "64Mi"}, "limits": {"cpu": "200m", "memory": "128Mi"}},
                        }
                    ]
                },
            },
        },
    }
    discovery = {
        "namespace": "dev-team",
        "is_mock": False,
        "manifests": {"crash-app": manifest},
        "pod_logs": {"crash-app-1": "ERROR: connection refused to redis:6379"},
        "events": [],
    }
    diagnostics = {
        "incidents": [
            {
                "namespace": "dev-team",
                "deployment_name": "crash-app",
                "pod_name": "crash-app-1",
                "container_name": "app",
                "failure_type": "CrashLoopBackOff",
                "evidence": [],
            }
        ]
    }
    out = ManifestAgent(settings=settings).run(discovery, diagnostics, {"pod_analyses": []})
    assert len(out["proposals"]) == 0
    assert len(out["manual_actions"]) == 1
    assert "abstain" in out["manual_actions"][0]["summary"].lower()


def test_oomkilled_preserves_allocate_memory_mb_env_var():
    settings = Settings(k8s_mode="mock", max_memory_limit_mi=2048)
    manifest = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "oom-demo", "namespace": "dev-team"},
        "spec": {
            "replicas": 1,
            "selector": {"matchLabels": {"app": "oom-demo"}},
            "template": {
                "metadata": {"labels": {"app": "oom-demo"}},
                "spec": {
                    "containers": [
                        {
                            "name": "app",
                            "image": "k8s-ops-sample-app:kind",
                            "env": [{"name": "ALLOCATE_MEMORY_MB", "value": "200"}],
                            "resources": {"requests": {"cpu": "100m", "memory": "64Mi"}, "limits": {"cpu": "250m", "memory": "128Mi"}},
                        }
                    ]
                },
            },
        },
    }
    cap = {
        "pod_analyses": [
            {
                "deployment": "oom-demo",
                "container": "app",
                "can_increase_memory": True,
                "recommended": {"cpu_request": "100m", "cpu_limit": "250m", "memory_request": "256Mi", "memory_limit": "512Mi"},
            }
        ]
    }
    discovery = {"namespace": "dev-team", "is_mock": False, "manifests": {"oom-demo": manifest}, "events": []}
    diagnostics = {
        "incidents": [
            {"namespace": "dev-team", "deployment_name": "oom-demo", "pod_name": "oom-1", "container_name": "app", "failure_type": "OOMKilled", "evidence": []}
        ]
    }
    out = ManifestAgent(settings=settings).run(discovery, diagnostics, cap)
    prop = out["proposals"][0]
    assert "ALLOCATE_MEMORY_MB" not in str(prop["patch_json"])
    assert prop["patch_json"]["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]["memory"] == "512Mi"


def test_pending_nodeselector_removal_emits_placement_warning():
    settings = Settings(k8s_mode="mock")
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
                            "name": "app",
                            "image": "k8s-ops-sample-app:kind",
                            "resources": {"requests": {"cpu": "50m", "memory": "64Mi"}, "limits": {"cpu": "200m", "memory": "128Mi"}},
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
        "events": [{"involved_object": "p-1", "type": "Warning", "reason": "FailedScheduling", "message": "didn't match Pod's node affinity/selector"}],
    }
    diagnostics = {
        "incidents": [
            {"namespace": "dev-team", "deployment_name": "pending-demo", "pod_name": "p-1", "container_name": "app", "failure_type": "Pending", "evidence": []}
        ]
    }
    manifest_out = ManifestAgent(settings=settings).run(discovery, diagnostics, {"pod_analyses": []})
    policy_out = PolicyAgent(PolicyEngine(settings=settings, rbac=RBACGuard(settings))).run(manifest_out)
    validated = policy_out["validated_proposals"][0]
    assert validated["policy_passed"] is True
    assert any("PLACEMENT CHANGE WARNING" in w for w in validated["policy_warnings"])


def test_policy_blocks_unapproved_registry_replica_cap_and_gitops_managed():
    settings = Settings(
        k8s_mode="mock",
        allowed_namespaces="dev-team",
        max_replicas=4,
        approved_registries="docker.io,k8s-ops",
    )
    engine = PolicyEngine(settings=settings, rbac=RBACGuard(settings))

    # 1. Unapproved registry
    bad_reg = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "x", "namespace": "dev-team"},
        "spec": {
            "replicas": 1,
            "template": {
                "spec": {
                    "containers": [
                        {
                            "name": "app",
                            "image": "evil.example.com/miner:1.0",
                            "resources": {"requests": {"cpu": "50m", "memory": "64Mi"}, "limits": {"cpu": "200m", "memory": "128Mi"}},
                        }
                    ]
                }
            },
        },
    }
    rules = {v.rule for v in engine.validate_manifest_dict(bad_reg, target_namespace="dev-team").violations}
    assert "UNAPPROVED_REGISTRY" in rules

    # 2. Replica cap exceeded
    too_many = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "x", "namespace": "dev-team"},
        "spec": {
            "replicas": 10,
            "template": {
                "spec": {
                    "containers": [
                        {
                            "name": "app",
                            "image": "k8s-ops-sample-app:kind",
                            "resources": {"requests": {"cpu": "50m", "memory": "64Mi"}, "limits": {"cpu": "200m", "memory": "128Mi"}},
                        }
                    ]
                }
            },
        },
    }
    rules = {v.rule for v in engine.validate_manifest_dict(too_many, target_namespace="dev-team").violations}
    assert "REPLICA_CAP_EXCEEDED" in rules

    # 3. GitOps-managed workload refused (FR-05)
    gitops = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": "x",
            "namespace": "dev-team",
            "annotations": {"argocd.argoproj.io/tracking-id": "app:apps/Deployment:dev-team/x"},
        },
        "spec": {
            "replicas": 1,
            "template": {
                "spec": {
                    "containers": [
                        {
                            "name": "app",
                            "image": "k8s-ops-sample-app:kind",
                            "resources": {"requests": {"cpu": "50m", "memory": "64Mi"}, "limits": {"cpu": "200m", "memory": "128Mi"}},
                        }
                    ]
                }
            },
        },
    }
    rules = {v.rule for v in engine.validate_manifest_dict(gitops, target_namespace="dev-team").violations}
    assert "GITOPS_MANAGED" in rules


def test_approver_derived_from_token_and_dry_run_revisions_recorded(tmp_path, monkeypatch):
    # Production refuses empty tokens
    try:
        validate_startup_security(Settings(app_env="production", api_auth_token="", api_auth_tokens=""))
        assert False, "Should have refused startup without tokens"
    except RuntimeError:
        pass

    db_url = f"sqlite:///{(tmp_path / 'p3.db').as_posix()}"
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("K8S_MODE", "mock")
    monkeypatch.setenv("AI_PROVIDER", "mock")
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("READONLY_NAMESPACES", "dev-team,test-team")
    monkeypatch.setenv("ALLOWED_NAMESPACES", "dev-team")
    monkeypatch.setenv("REMEDIATION_ENABLED", "true")
    monkeypatch.setenv("API_AUTH_TOKEN", "")
    monkeypatch.setenv("API_AUTH_TOKENS", "tok-alice:alice-sre,tok-bob:bob-lead")
    monkeypatch.setenv("AUTO_MONITOR_ENABLED", "false")

    get_settings.cache_clear()
    deps.get_orchestrator.cache_clear()
    deps.get_auto_monitor.cache_clear()
    deps.get_eks_connector.cache_clear()
    db_session_mod.reconfigure_engine(db_url)
    reset_mock_cluster()

    headers = {"X-API-Token": "tok-alice"}
    with TestClient(app) as tc:
        diag = tc.post(
            "/api/workflows/diagnose",
            json={"namespace": "dev-team", "target_deployment": "crashloop-demo"},
            headers=headers,
        )
        assert diag.status_code == 201
        rec = diag.json()["recommendations"][0]
        assert rec["dry_run_passed"] is True
        assert "passed" in rec["dry_run_message"]

        # Attempt to spoof operator_name in JSON body -> MUST record alice-sre (from token)
        approve = tc.post(
            f"/api/approvals/{rec['id']}/approve",
            json={"operator_name": "spoofed-admin", "comment": "dry-run verified"},
            headers=headers,
        )
        assert approve.status_code == 200
        rem = approve.json()["remediation"]
        assert rem["status"] == "succeeded"
        assert rem["revision_before"] != ""
        assert rem["revision_after"] != ""
        assert "passed" in rem["dry_run_result"]

        db = db_session_mod.SessionLocal()
        try:
            approval = db.query(ApprovalRecord).filter_by(recommendation_id=rec["id"]).first()
            assert approval.operator_name == "alice-sre"
            rem_row = db.query(RemediationRecord).filter_by(recommendation_id=rec["id"]).first()
            assert rem_row.diff_text != ""
            assert rem_row.revision_before != rem_row.revision_after
        finally:
            db.close()
