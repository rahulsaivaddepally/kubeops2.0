"""Phase 1 regression tests: unsafe or wrong remediation bugs.

Every test here reproduces one Phase 1 bug and should FAIL before fixes are
applied, then PASS after fixes are applied.
"""

from copy import deepcopy
import pytest

from app.agents.capacity_agent import CapacityAgent
from app.agents.diagnostics_agent import DiagnosticsAgent
from app.agents.discovery_agent import DiscoveryAgent
from app.agents.manifest_agent import ManifestAgent
from app.agents.policy_agent import PolicyAgent
from app.database.models import ApprovalRecord, DiagnosticReport, Recommendation
from app.orchestrator.workflow import OperationsWorkflowOrchestrator
from app.security.remediation_executor import RemediationExecutor
from app.services.llm_service import LLMService
from app.services.prometheus_service import PrometheusService
from app.services.yaml_utils import clean_k8s_manifest, to_yaml


class _FakePrometheus:
    def __init__(self, pods_metrics):
        self._pods_metrics = pods_metrics

    def get_namespace_pod_metrics(self, _namespace):
        return {"available": True, "source": "prometheus", "reason": "ok", "pods": self._pods_metrics}


def _oom_discovery(mem_limit="2Gi", mem_req="1Gi", container_name="app", extra_containers=None):
    containers = list(extra_containers or [])
    containers.append(
        {
            "name": container_name,
            "image": "myorg/api:1.2.3",
            "ready": False,
            "state": "waiting",
            "reason": "CrashLoopBackOff",
            "restart_count": 3,
            "last_terminated": {"reason": "OOMKilled", "exit_code": 137},
            "resources": {
                "requests": {"cpu": "100m", "memory": mem_req},
                "limits": {"cpu": "500m", "memory": mem_limit},
            },
        }
    )
    manifest_containers = [
        {
            "name": c["name"],
            "image": c["image"],
            "resources": c["resources"],
            "securityContext": {"privileged": False, "allowPrivilegeEscalation": False},
        }
        for c in containers
    ]
    return {
        "namespace": "dev-team",
        "is_mock": False,
        "pods": [
            {
                "name": "api-abc-123",
                "deployment": "api",
                "phase": "Running",
                "ready": False,
                "restarts": 3,
                "containers": containers,
            }
        ],
        "events": [],
        "pod_logs": {},
        "manifests": {
            "api": {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "metadata": {"name": "api", "namespace": "dev-team"},
                "spec": {
                    "replicas": 1,
                    "template": {"spec": {"containers": manifest_containers}},
                },
            }
        },
    }


# --- 1.1: OOMKilled memory limit must never decrease & must respect MAX_MEMORY_LIMIT_MI ---

def test_capacity_oomkilled_2gi_never_recommends_smaller_limit(mock_client, test_settings):
    discovery = _oom_discovery(mem_limit="2Gi", mem_req="1Gi")
    diagnostics = DiagnosticsAgent(LLMService(test_settings)).run(discovery)
    capacity = CapacityAgent(mock_client, PrometheusService(test_settings)).run(discovery, diagnostics)

    analysis = capacity["pod_analyses"][0]
    # MAX_MEMORY_LIMIT_MI is 2048Mi; 2Gi == 2048Mi, so no safe increase is possible.
    assert analysis["recommended"] is None or analysis["recommended"]["memory_limit_mi"] > 2048
    assert analysis.get("can_increase_memory") is False
    assert "max" in analysis["basis"].lower() or "policy" in analysis["basis"].lower()


def test_capacity_oomkilled_metrics_branch_never_goes_below_current_limit(mock_client, test_settings):
    discovery = _oom_discovery(mem_limit="1Gi", mem_req="512Mi")
    diagnostics = DiagnosticsAgent(LLMService(test_settings)).run(discovery)
    fake_prom = _FakePrometheus({"api-abc-123": {"cpu_millicores": 100.0, "memory_mi": 200.0}})
    capacity = CapacityAgent(mock_client, fake_prom).run(discovery, diagnostics)

    analysis = capacity["pod_analyses"][0]
    assert analysis["recommended"]["memory_limit_mi"] > 1024
    assert analysis["recommended"]["memory_limit_mi"] <= test_settings.max_memory_limit_mi


# --- 1.2: ImagePullBackOff must never guess or substitute arbitrary images ---

@pytest.mark.parametrize("bad_image", ["myorg/payments", "myorg/payments:v9", "nginx:bad-custom-tag"])
def test_manifest_imagepull_never_guesses_image_outside_mock_demo(test_settings, bad_image):
    discovery = {
        "namespace": "dev-team",
        "is_mock": False,
        "pods": [{"name": "pay-1", "deployment": "payments", "containers": [{"name": "pay", "image": bad_image}]}],
        "events": [],
        "manifests": {
            "payments": {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "metadata": {"name": "payments", "namespace": "dev-team"},
                "spec": {
                    "replicas": 1,
                    "template": {
                        "spec": {
                            "containers": [
                                {
                                    "name": "pay",
                                    "image": bad_image,
                                    "resources": {"requests": {"cpu": "100m", "memory": "128Mi"}, "limits": {"cpu": "200m", "memory": "256Mi"}},
                                    "securityContext": {"privileged": False, "allowPrivilegeEscalation": False},
                                }
                            ]
                        }
                    },
                },
            }
        },
    }
    diagnostics = {
        "incidents": [
            {
                "namespace": "dev-team",
                "deployment_name": "payments",
                "pod_name": "pay-1",
                "container_name": "pay",
                "failure_type": "ImagePullBackOff",
                "severity": "high",
                "root_cause": f"Failed to pull '{bad_image}'",
                "evidence": [{"source": "container_status", "detail": f"image={bad_image}"}],
            }
        ]
    }
    out = ManifestAgent().run(discovery, diagnostics, {"pod_analyses": []})
    assert out["proposals"] == []
    assert len(out.get("manual_actions", [])) == 1
    assert "manual" in out["manual_actions"][0]["summary"].lower()


# --- 1.3: CrashLoopBackOff must only flip CRASH_ON_START if it exists and is "true" ---

def test_manifest_crashloop_does_not_inject_crash_on_start_for_postgres():
    discovery = {
        "namespace": "dev-team",
        "is_mock": False,
        "manifests": {
            "db": {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "metadata": {"name": "db", "namespace": "dev-team"},
                "spec": {
                    "replicas": 1,
                    "template": {
                        "spec": {
                            "containers": [
                                {
                                    "name": "postgres",
                                    "image": "postgres:16",
                                    "env": [{"name": "POSTGRES_DB", "value": "app"}],
                                    "resources": {"requests": {"cpu": "100m", "memory": "128Mi"}, "limits": {"cpu": "500m", "memory": "512Mi"}},
                                    "securityContext": {"privileged": False, "allowPrivilegeEscalation": False},
                                }
                            ]
                        }
                    },
                },
            }
        },
    }
    diagnostics = {
        "incidents": [
            {
                "namespace": "dev-team",
                "deployment_name": "db",
                "pod_name": "db-1",
                "container_name": "postgres",
                "failure_type": "CrashLoopBackOff",
                "severity": "high",
                "root_cause": "Container exited with code 1",
                "evidence": [],
            }
        ]
    }
    out = ManifestAgent().run(discovery, diagnostics, {"pod_analyses": []})
    assert out["proposals"] == []
    assert len(out.get("manual_actions", [])) == 1


# --- 1.4: Unsupported failure types create NO Recommendation ---

@pytest.mark.parametrize("failure_type", ["CreateContainerConfigError", "InvalidImageName"])
def test_manifest_unsupported_failure_creates_no_proposal(failure_type):
    discovery = {
        "namespace": "dev-team",
        "is_mock": False,
        "manifests": {
            "svc": {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "metadata": {"name": "svc", "namespace": "dev-team"},
                "spec": {
                    "replicas": 1,
                    "template": {
                        "spec": {
                            "containers": [
                                {
                                    "name": "svc",
                                    "image": "myorg/svc:1.0",
                                    "resources": {"requests": {"cpu": "100m", "memory": "128Mi"}, "limits": {"cpu": "200m", "memory": "256Mi"}},
                                    "securityContext": {"privileged": False, "allowPrivilegeEscalation": False},
                                }
                            ]
                        }
                    },
                },
            }
        },
    }
    diagnostics = {
        "incidents": [
            {
                "namespace": "dev-team",
                "deployment_name": "svc",
                "pod_name": "svc-1",
                "container_name": "svc",
                "failure_type": failure_type,
                "severity": "high",
                "root_cause": f"Failed: {failure_type}",
                "evidence": [],
            }
        ]
    }
    out = ManifestAgent().run(discovery, diagnostics, {"pod_analyses": []})
    assert out["proposals"] == []
    assert len(out.get("manual_actions", [])) == 1


# --- 1.5: Pending acts only when scheduler events support the change ---

def test_manifest_pending_pvc_or_taint_does_not_overwrite_resources_or_nodeselector():
    discovery = {
        "namespace": "dev-team",
        "is_mock": False,
        "manifests": {
            "worker": {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "metadata": {"name": "worker", "namespace": "dev-team"},
                "spec": {
                    "replicas": 1,
                    "template": {
                        "spec": {
                            "nodeSelector": {"disktype": "ssd"},
                            "containers": [
                                {
                                    "name": "worker",
                                    "image": "myorg/worker:1.0",
                                    "resources": {"requests": {"cpu": "500m", "memory": "512Mi"}, "limits": {"cpu": "1", "memory": "1Gi"}},
                                    "securityContext": {"privileged": False, "allowPrivilegeEscalation": False},
                                }
                            ],
                        }
                    },
                },
            }
        },
    }
    diagnostics = {
        "incidents": [
            {
                "namespace": "dev-team",
                "deployment_name": "worker",
                "pod_name": "worker-1",
                "container_name": "worker",
                "failure_type": "Pending",
                "severity": "high",
                "root_cause": "Unbound PVC",
                "evidence": [
                    {"source": "event:FailedScheduling", "detail": "0/2 nodes are available: pod has unbound immediate PersistentVolumeClaims."}
                ],
            }
        ]
    }
    capacity = {
        "pod_analyses": [
            {
                "deployment": "worker",
                "container": "worker",
                "recommended": {"cpu_request": "100m", "cpu_limit": "300m", "memory_request": "128Mi", "memory_limit": "256Mi"},
            }
        ]
    }
    out = ManifestAgent().run(discovery, diagnostics, capacity)
    assert out["proposals"] == []
    assert len(out.get("manual_actions", [])) == 1


# --- 1.6: Mock imagepull-demo uses nginxinc/nginx-unprivileged on port 8080 ---

def test_mock_imagepull_uses_unprivileged_nginx_on_port_8080(mock_client, test_settings):
    discovery = DiscoveryAgent(mock_client).run("dev-team", target_deployment="imagepull-demo")
    dep = discovery["manifests"]["imagepull-demo"]
    port = dep["spec"]["template"]["spec"]["containers"][0]["ports"][0]["containerPort"]
    assert port == 8080

    diagnostics = DiagnosticsAgent(LLMService(test_settings)).run(discovery)
    capacity = CapacityAgent(mock_client, PrometheusService(test_settings)).run(discovery, diagnostics)
    manifest = ManifestAgent().run(discovery, diagnostics, capacity)
    assert len(manifest["proposals"]) == 1
    assert "nginxinc/nginx-unprivileged" in manifest["proposals"][0]["proposed_yaml"]


# --- 1.7: Multi-container uses incident's container_name & multi-pod deduplicates incidents ---

def test_manifest_and_capacity_target_incident_container_not_index_zero(mock_client, test_settings):
    sidecar = {
        "name": "envoy-sidecar",
        "image": "envoyproxy/envoy:v1.30.0",
        "ready": True,
        "state": "running",
        "reason": "Running",
        "restart_count": 0,
        "last_terminated": None,
        "resources": {"requests": {"cpu": "50m", "memory": "64Mi"}, "limits": {"cpu": "100m", "memory": "128Mi"}},
    }
    discovery = _oom_discovery(mem_limit="256Mi", mem_req="128Mi", container_name="main-api", extra_containers=[sidecar])
    diagnostics = DiagnosticsAgent(LLMService(test_settings)).run(discovery)
    assert diagnostics["incidents"][0]["container_name"] == "main-api"

    capacity = CapacityAgent(mock_client, PrometheusService(test_settings)).run(discovery, diagnostics)
    main_cap = [c for c in capacity["pod_analyses"] if c["container"] == "main-api"]
    assert len(main_cap) == 1
    assert main_cap[0]["current"]["memory_limit_mi"] == 256

    manifest = ManifestAgent().run(discovery, diagnostics, capacity)
    assert len(manifest["proposals"]) == 1
    patch_containers = manifest["proposals"][0]["patch_json"]["spec"]["template"]["spec"]["containers"]
    assert len(patch_containers) == 1
    assert patch_containers[0]["name"] == "main-api"


def test_diagnostics_deduplicates_identical_deployment_incidents(test_settings):
    base_pod = {
        "deployment": "api",
        "phase": "Running",
        "ready": False,
        "restarts": 5,
        "containers": [
            {
                "name": "app",
                "image": "myorg/api:1.0",
                "ready": False,
                "reason": "CrashLoopBackOff",
                "restart_count": 5,
                "last_terminated": {"reason": "Error", "exit_code": 1},
                "resources": {"requests": {"cpu": "50m", "memory": "64Mi"}, "limits": {"cpu": "200m", "memory": "128Mi"}},
            }
        ],
    }
    discovery = {
        "namespace": "dev-team",
        "pods": [dict(base_pod, name="api-pod-1"), dict(base_pod, name="api-pod-2")],
        "events": [],
        "pod_logs": {},
    }
    diagnostics = DiagnosticsAgent(LLMService(test_settings)).run(discovery)
    assert len(diagnostics["incidents"]) == 1


# --- 1.8: PolicyEngine checks initContainers AND rejects namespace mismatch ---

def test_policy_rejects_privileged_init_container(policy_engine):
    bad_yaml = """
apiVersion: apps/v1
kind: Deployment
metadata:
  name: init-priv
  namespace: dev-team
spec:
  replicas: 1
  template:
    spec:
      initContainers:
        - name: init-setup
          image: busybox:1.36
          securityContext:
            privileged: true
          resources:
            requests: { cpu: 50m, memory: 64Mi }
            limits: { cpu: 100m, memory: 128Mi }
      containers:
        - name: app
          image: nginxinc/nginx-unprivileged:1.27-alpine
          resources:
            requests: { cpu: 100m, memory: 128Mi }
            limits: { cpu: 200m, memory: 256Mi }
          securityContext:
            privileged: false
            allowPrivilegeEscalation: false
"""
    result = policy_engine.validate_manifest_yaml(bad_yaml, target_namespace="dev-team")
    assert result.passed is False
    assert any(v.rule == "PRIVILEGED_CONTAINER" for v in result.violations)


def test_policy_rejects_metadata_namespace_mismatch(policy_engine):
    yaml_text = """
apiVersion: apps/v1
kind: Deployment
metadata:
  name: sneaky
  namespace: test-team
spec:
  replicas: 1
  template:
    spec:
      containers:
        - name: app
          image: nginxinc/nginx-unprivileged:1.27-alpine
          resources:
            requests: { cpu: 100m, memory: 128Mi }
            limits: { cpu: 200m, memory: 256Mi }
          securityContext:
            privileged: false
            allowPrivilegeEscalation: false
"""
    result = policy_engine.validate_manifest_yaml(yaml_text, target_namespace="dev-team")
    assert result.passed is False
    assert any(v.rule == "NAMESPACE_MISMATCH" for v in result.violations)


# --- 1.9: RemediationExecutor detects drift & validates live + patch_json ---

def test_executor_blocks_tampered_patch_json_even_when_proposed_yaml_is_safe(mock_client, policy_engine, db_session):
    live = clean_k8s_manifest(mock_client.get_deployment_manifest("dev-team", "crashloop-demo"))
    old_yaml = to_yaml(live)
    safe_proposed = deepcopy(live)
    safe_proposed["spec"]["template"]["spec"]["containers"][0]["env"][1]["value"] = "false"

    report = DiagnosticReport(thread_id="t-tamper", namespace="dev-team", status="awaiting_approval", state_snapshot={})
    db_session.add(report)
    db_session.flush()
    rec = Recommendation(
        report_id=report.id,
        namespace="dev-team",
        resource_kind="Deployment",
        resource_name="crashloop-demo",
        summary="Looks safe",
        old_yaml=old_yaml,
        proposed_yaml=to_yaml(safe_proposed),
        patch_json={
            "spec": {
                "template": {
                    "spec": {
                        "containers": [
                            {"name": "app", "securityContext": {"privileged": True, "allowPrivilegeEscalation": False}}
                        ]
                    }
                }
            }
        },
        policy_passed=True,
    )
    db_session.add(rec)
    db_session.flush()
    db_session.add(ApprovalRecord(recommendation_id=rec.id, operator_name="alice", decision="approved", comment="ok"))
    db_session.commit()

    executor = RemediationExecutor(cluster_client=mock_client, rbac=mock_client.rbac, policy=policy_engine)
    result = executor.execute_approved_recommendation(db_session, rec, actor="executor")
    assert result["status"] == "denied"
    assert "policy" in result["error"].lower()


def test_executor_refuses_when_live_deployment_changed_since_diagnosis(mock_client, policy_engine, db_session):
    live = clean_k8s_manifest(mock_client.get_deployment_manifest("dev-team", "crashloop-demo"))
    stale_old = deepcopy(live)
    stale_old["spec"]["replicas"] = 3  # Differs from live replicas=1
    proposed = deepcopy(live)
    proposed["spec"]["template"]["spec"]["containers"][0]["env"][1]["value"] = "false"

    report = DiagnosticReport(thread_id="t-drift", namespace="dev-team", status="awaiting_approval", state_snapshot={})
    db_session.add(report)
    db_session.flush()
    rec = Recommendation(
        report_id=report.id,
        namespace="dev-team",
        resource_kind="Deployment",
        resource_name="crashloop-demo",
        summary="Fix crash",
        old_yaml=to_yaml(stale_old),
        proposed_yaml=to_yaml(proposed),
        patch_json={
            "spec": {
                "template": {
                    "spec": {"containers": [{"name": "app", "env": [{"name": "CRASH_ON_START", "value": "false"}]}]}
                }
            }
        },
        policy_passed=True,
    )
    db_session.add(rec)
    db_session.flush()
    db_session.add(ApprovalRecord(recommendation_id=rec.id, operator_name="alice", decision="approved", comment="ok"))
    db_session.commit()

    executor = RemediationExecutor(cluster_client=mock_client, rbac=mock_client.rbac, policy=policy_engine)
    result = executor.execute_approved_recommendation(db_session, rec, actor="executor")
    assert result["status"] == "denied"
    assert "changed" in result["error"].lower()
