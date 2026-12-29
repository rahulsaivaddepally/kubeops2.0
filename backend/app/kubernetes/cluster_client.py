"""Official Kubernetes Python Client wrapper + clearly labeled Mock mode.

Design principles:
1. Uses separate read-only discovery client vs remediation client so least-privilege
   credentials can be isolated on AWS EKS.
2. NEVER fabricates live cluster data: when running in `mock` mode, every response
   explicitly sets `data_source="mock"` and `is_mock=True`.
3. Redacts secrets/credentials from env vars and logs before returning data.
"""

from copy import deepcopy
from datetime import datetime, timezone
import logging
from typing import Any, Dict, List, Optional

import httpx

from app.config import Settings, get_settings
from app.security.rbac import RBACGuard
from app.security.sanitizer import redact_text, sanitize_container_env, sanitize_manifest_dict

logger = logging.getLogger(__name__)


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def apply_strategic_patch(base: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    """Strategic-style merge helper shared by mock patching and pre-apply validation.

    Setting a dict field to `None` deletes that key (matching Kubernetes merge patch
    semantics, e.g. removing `nodeSelector`).
    """
    result = deepcopy(base)
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        elif key == "containers" and isinstance(value, list) and isinstance(result.get(key), list):
            existing_by_name = {c.get("name"): c for c in result[key]}
            merged_by_name = {c.get("name"): deepcopy(c) for c in result[key]}
            order = [c.get("name") for c in result[key]]
            for p_item in value:
                name = p_item.get("name")
                if name in existing_by_name:
                    merged_by_name[name] = apply_strategic_patch(existing_by_name[name], p_item)
                else:
                    merged_by_name[name] = deepcopy(p_item)
                    order.append(name)
            result[key] = [merged_by_name[n] for n in order]
        elif key == "env" and isinstance(value, list) and isinstance(result.get(key), list):
            existing_by_name = {e.get("name"): deepcopy(e) for e in result[key]}
            order = [e.get("name") for e in result[key]]
            for e in value:
                ename = e.get("name")
                if ename not in existing_by_name:
                    order.append(ename)
                existing_by_name[ename] = deepcopy(e)
            result[key] = [existing_by_name[n] for n in order]
        elif isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = apply_strategic_patch(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


def _deep_merge(base: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    return apply_strategic_patch(base, patch)


class _MockClusterState:
    """In-memory simulated cluster for beginner development without AWS EKS.

    Includes all 4 required failure scenarios inside `dev-team` and a healthy
    protected application inside `test-team` so RBAC cross-namespace denial
    can be demonstrated immediately.
    """

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        now = _utc_iso()
        self.namespaces = ["dev-team", "test-team", "default"]

        self.deployments: Dict[tuple[str, str], Dict[str, Any]] = {
            ("dev-team", "crashloop-demo"): {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "metadata": {"name": "crashloop-demo", "namespace": "dev-team", "labels": {"app": "crashloop-demo"}},
                "spec": {
                    "replicas": 1,
                    "selector": {"matchLabels": {"app": "crashloop-demo"}},
                    "template": {
                        "metadata": {"labels": {"app": "crashloop-demo"}},
                        "spec": {
                            "securityContext": {"runAsNonRoot": True, "runAsUser": 1000},
                            "containers": [
                                {
                                    "name": "app",
                                    "image": "k8s-ops/sample-app:1.0.0",
                                    "imagePullPolicy": "IfNotPresent",
                                    "ports": [{"containerPort": 5000}],
                                    "env": [
                                        {"name": "APP_NAME", "value": "crashloop-demo"},
                                        {"name": "CRASH_ON_START", "value": "true"},
                                        {"name": "CRASH_EXIT_CODE", "value": "1"},
                                    ],
                                    "resources": {
                                        "requests": {"cpu": "50m", "memory": "64Mi"},
                                        "limits": {"cpu": "200m", "memory": "128Mi"},
                                    },
                                    "securityContext": {"allowPrivilegeEscalation": False, "privileged": False},
                                }
                            ],
                        },
                    },
                },
            },
            ("dev-team", "imagepull-demo"): {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "metadata": {"name": "imagepull-demo", "namespace": "dev-team", "labels": {"app": "imagepull-demo"}},
                "spec": {
                    "replicas": 1,
                    "selector": {"matchLabels": {"app": "imagepull-demo"}},
                    "template": {
                        "metadata": {"labels": {"app": "imagepull-demo"}},
                        "spec": {
                            "securityContext": {"runAsNonRoot": True, "runAsUser": 1000},
                            "containers": [
                                {
                                    "name": "web",
                                    "image": "nginx:this-tag-does-not-exist-999",
                                    "imagePullPolicy": "IfNotPresent",
                                    "ports": [{"containerPort": 8080}],
                                    "resources": {
                                        "requests": {"cpu": "50m", "memory": "64Mi"},
                                        "limits": {"cpu": "200m", "memory": "128Mi"},
                                    },
                                    "securityContext": {"allowPrivilegeEscalation": False, "privileged": False},
                                }
                            ],
                        },
                    },
                },
            },
            ("dev-team", "pending-demo"): {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "metadata": {"name": "pending-demo", "namespace": "dev-team", "labels": {"app": "pending-demo"}},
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
                                    "command": ["python", "-c", "import time; time.sleep(3600)"],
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
            },
            ("dev-team", "oomkilled-demo"): {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "metadata": {"name": "oomkilled-demo", "namespace": "dev-team", "labels": {"app": "oomkilled-demo"}},
                "spec": {
                    "replicas": 1,
                    "selector": {"matchLabels": {"app": "oomkilled-demo"}},
                    "template": {
                        "metadata": {"labels": {"app": "oomkilled-demo"}},
                        "spec": {
                            "securityContext": {"runAsNonRoot": True, "runAsUser": 1000},
                            "containers": [
                                {
                                    "name": "app",
                                    "image": "k8s-ops/sample-app:1.0.0",
                                    "imagePullPolicy": "IfNotPresent",
                                    "ports": [{"containerPort": 5000}],
                                    "env": [
                                        {"name": "APP_NAME", "value": "oomkilled-demo"},
                                        {"name": "ALLOCATE_MEMORY_MB", "value": "200"},
                                    ],
                                    "resources": {
                                        "requests": {"cpu": "100m", "memory": "64Mi"},
                                        "limits": {"cpu": "250m", "memory": "128Mi"},
                                    },
                                    "securityContext": {"allowPrivilegeEscalation": False, "privileged": False},
                                }
                            ],
                        },
                    },
                },
            },
            ("test-team", "protected-billing-api"): {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "metadata": {
                    "name": "protected-billing-api",
                    "namespace": "test-team",
                    "labels": {"app": "protected-billing-api"},
                },
                "spec": {
                    "replicas": 2,
                    "selector": {"matchLabels": {"app": "protected-billing-api"}},
                    "template": {
                        "metadata": {"labels": {"app": "protected-billing-api"}},
                        "spec": {
                            "securityContext": {"runAsNonRoot": True, "runAsUser": 1000},
                            "containers": [
                                {
                                    "name": "api",
                                    "image": "k8s-ops/sample-app:1.0.0",
                                    "ports": [{"containerPort": 5000}],
                                    "resources": {
                                        "requests": {"cpu": "100m", "memory": "128Mi"},
                                        "limits": {"cpu": "300m", "memory": "256Mi"},
                                    },
                                    "securityContext": {"allowPrivilegeEscalation": False, "privileged": False},
                                }
                            ],
                        },
                    },
                },
            },
        }

        for dep_val in self.deployments.values():
            dep_val.setdefault("metadata", {}).setdefault("annotations", {}).setdefault(
                "deployment.kubernetes.io/revision", "1"
            )

        self.pods: Dict[str, List[Dict[str, Any]]] = {
            "dev-team": [
                {
                    "name": "crashloop-demo-6f89b7c4d-x2k9p",
                    "namespace": "dev-team",
                    "deployment": "crashloop-demo",
                    "phase": "Running",
                    "node": "ip-10-0-1-21.ec2.internal",
                    "ready": False,
                    "restarts": 7,
                    "containers": [
                        {
                            "name": "app",
                            "image": "k8s-ops/sample-app:1.0.0",
                            "ready": False,
                            "state": "waiting",
                            "reason": "CrashLoopBackOff",
                            "message": "back-off 5m0s restarting failed container=app",
                            "restart_count": 7,
                            "last_terminated": {
                                "reason": "Error",
                                "exit_code": 1,
                                "message": "CRASH_ON_START=true triggered intentional exit",
                            },
                            "resources": {
                                "requests": {"cpu": "50m", "memory": "64Mi"},
                                "limits": {"cpu": "200m", "memory": "128Mi"},
                            },
                        }
                    ],
                    "created_at": now,
                },
                {
                    "name": "imagepull-demo-7c4d9f5b2-m4n8q",
                    "namespace": "dev-team",
                    "deployment": "imagepull-demo",
                    "phase": "Pending",
                    "node": "ip-10-0-1-22.ec2.internal",
                    "ready": False,
                    "restarts": 0,
                    "containers": [
                        {
                            "name": "web",
                            "image": "nginx:this-tag-does-not-exist-999",
                            "ready": False,
                            "state": "waiting",
                            "reason": "ImagePullBackOff",
                            "message": "Back-off pulling image 'nginx:this-tag-does-not-exist-999'",
                            "restart_count": 0,
                            "last_terminated": None,
                            "resources": {
                                "requests": {"cpu": "50m", "memory": "64Mi"},
                                "limits": {"cpu": "200m", "memory": "128Mi"},
                            },
                        }
                    ],
                    "created_at": now,
                },
                {
                    "name": "pending-demo-5d9b8c7a1-p7z3r",
                    "namespace": "dev-team",
                    "deployment": "pending-demo",
                    "phase": "Pending",
                    "node": "",
                    "ready": False,
                    "restarts": 0,
                    "containers": [
                        {
                            "name": "worker",
                            "image": "python:3.12-slim",
                            "ready": False,
                            "state": "waiting",
                            "reason": "Pending",
                            "message": "0/2 nodes are available: 2 Insufficient cpu, 2 Insufficient memory, 2 node(s) didn't match Pod's node affinity/selector.",
                            "restart_count": 0,
                            "last_terminated": None,
                            "resources": {
                                "requests": {"cpu": "64", "memory": "256Gi"},
                                "limits": {"cpu": "64", "memory": "256Gi"},
                            },
                        }
                    ],
                    "created_at": now,
                },
                {
                    "name": "oomkilled-demo-8b3e2a1f6-w9v1t",
                    "namespace": "dev-team",
                    "deployment": "oomkilled-demo",
                    "phase": "Running",
                    "node": "ip-10-0-1-21.ec2.internal",
                    "ready": False,
                    "restarts": 5,
                    "containers": [
                        {
                            "name": "app",
                            "image": "k8s-ops/sample-app:1.0.0",
                            "ready": False,
                            "state": "waiting",
                            "reason": "CrashLoopBackOff",
                            "message": "back-off 2m40s restarting failed container=app",
                            "restart_count": 5,
                            "last_terminated": {
                                "reason": "OOMKilled",
                                "exit_code": 137,
                                "message": "Container exceeded memory limit 128Mi while allocating 200MB",
                            },
                            "resources": {
                                "requests": {"cpu": "100m", "memory": "64Mi"},
                                "limits": {"cpu": "250m", "memory": "128Mi"},
                            },
                        }
                    ],
                    "created_at": now,
                },
            ],
            "test-team": [
                {
                    "name": "protected-billing-api-5f6c8d-a1b2c",
                    "namespace": "test-team",
                    "deployment": "protected-billing-api",
                    "phase": "Running",
                    "node": "ip-10-0-1-22.ec2.internal",
                    "ready": True,
                    "restarts": 0,
                    "containers": [
                        {
                            "name": "api",
                            "image": "k8s-ops/sample-app:1.0.0",
                            "ready": True,
                            "state": "running",
                            "reason": "Running",
                            "message": "",
                            "restart_count": 0,
                            "last_terminated": None,
                            "resources": {
                                "requests": {"cpu": "100m", "memory": "128Mi"},
                                "limits": {"cpu": "300m", "memory": "256Mi"},
                            },
                        }
                    ],
                    "created_at": now,
                },
                {
                    "name": "protected-billing-api-5f6c8d-d3e4f",
                    "namespace": "test-team",
                    "deployment": "protected-billing-api",
                    "phase": "Running",
                    "node": "ip-10-0-1-21.ec2.internal",
                    "ready": True,
                    "restarts": 0,
                    "containers": [
                        {
                            "name": "api",
                            "image": "k8s-ops/sample-app:1.0.0",
                            "ready": True,
                            "state": "running",
                            "reason": "Running",
                            "message": "",
                            "restart_count": 0,
                            "last_terminated": None,
                            "resources": {
                                "requests": {"cpu": "100m", "memory": "128Mi"},
                                "limits": {"cpu": "300m", "memory": "256Mi"},
                            },
                        }
                    ],
                    "created_at": now,
                },
            ],
            "default": [],
        }

        self.services: Dict[str, List[Dict[str, Any]]] = {
            "dev-team": [
                {"name": "crashloop-demo", "namespace": "dev-team", "type": "ClusterIP", "cluster_ip": "10.100.12.10", "ports": [5000]},
                {"name": "imagepull-demo", "namespace": "dev-team", "type": "ClusterIP", "cluster_ip": "10.100.12.11", "ports": [80]},
                {"name": "oomkilled-demo", "namespace": "dev-team", "type": "ClusterIP", "cluster_ip": "10.100.12.12", "ports": [5000]},
            ],
            "test-team": [
                {"name": "protected-billing-api", "namespace": "test-team", "type": "ClusterIP", "cluster_ip": "10.100.20.5", "ports": [5000]},
            ],
            "default": [
                {"name": "kubernetes", "namespace": "default", "type": "ClusterIP", "cluster_ip": "10.100.0.1", "ports": [443]},
            ],
        }

        self.events: Dict[str, List[Dict[str, Any]]] = {
            "dev-team": [
                {
                    "type": "Warning",
                    "reason": "BackOff",
                    "message": "Back-off restarting failed container app in pod crashloop-demo-6f89b7c4d-x2k9p",
                    "involved_object": "crashloop-demo-6f89b7c4d-x2k9p",
                    "count": 14,
                    "timestamp": now,
                },
                {
                    "type": "Warning",
                    "reason": "Failed",
                    "message": "Failed to pull image 'nginx:this-tag-does-not-exist-999': rpc error: manifest unknown",
                    "involved_object": "imagepull-demo-7c4d9f5b2-m4n8q",
                    "count": 4,
                    "timestamp": now,
                },
                {
                    "type": "Warning",
                    "reason": "FailedScheduling",
                    "message": "0/2 nodes are available: 2 Insufficient cpu (requested 64), 2 Insufficient memory (requested 256Gi), 2 node(s) didn't match Pod's node affinity/selector (nonexistent-gpu-node=ultra-rare).",
                    "involved_object": "pending-demo-5d9b8c7a1-p7z3r",
                    "count": 9,
                    "timestamp": now,
                },
                {
                    "type": "Warning",
                    "reason": "OOMKilling",
                    "message": "Memory cgroup out of memory: Killed process 1 (python) total-vm:212MB, limit:128Mi",
                    "involved_object": "oomkilled-demo-8b3e2a1f6-w9v1t",
                    "count": 5,
                    "timestamp": now,
                },
            ],
            "test-team": [],
            "default": [],
        }

        self.logs: Dict[tuple[str, str], str] = {
            ("dev-team", "crashloop-demo-6f89b7c4d-x2k9p"): (
                "INFO: Starting demo app 'crashloop-demo' v1.0.0\n"
                "ERROR: CRASH_ON_START=true detected! Simulating fatal startup error.\n"
                "CRITICAL: Exiting with status code 1\n"
            ),
            ("dev-team", "imagepull-demo-7c4d9f5b2-m4n8q"): (
                "No container logs available: container 'web' has never started (ImagePullBackOff)."
            ),
            ("dev-team", "pending-demo-5d9b8c7a1-p7z3r"): (
                "No container logs available: pod is unscheduled (Pending)."
            ),
            ("dev-team", "oomkilled-demo-8b3e2a1f6-w9v1t"): (
                "INFO: Starting demo app 'oomkilled-demo' v1.0.0\n"
                "INFO: ALLOCATE_MEMORY_MB=200 configured\n"
                "INFO: Allocating memory chunk 1/4 (50 MB)...\n"
                "INFO: Allocating memory chunk 2/4 (100 MB)...\n"
                "INFO: Allocating memory chunk 3/4 (150 MB)... (process killed with SIGKILL / exit code 137)\n"
            ),
            ("test-team", "protected-billing-api-5f6c8d-a1b2c"): (
                "INFO: Starting protected-billing-api v1.0.0\nINFO: Listening on 0.0.0.0:5000\nINFO: GET /health 200 OK\n"
            ),
        }

    def mark_deployment_remediated(self, namespace: str, name: str, patched_manifest: Dict[str, Any]) -> None:
        self.deployments[(namespace, name)] = patched_manifest
        containers = (
            patched_manifest.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])
        )
        primary = containers[0] if containers else {}
        image = str(primary.get("image", "unknown"))
        resources = primary.get("resources", {})
        image_invalid = any(
            marker in image.lower()
            for marker in ("does-not-exist", "nonexistent", "invalid-image", "broken-tag", "bad-tag")
        )
        now = _utc_iso()

        new_pods = []
        for pod in self.pods.get(namespace, []):
            if pod.get("deployment") == name:
                updated = deepcopy(pod)
                if image_invalid:
                    # Honest mock mode: patching with a nonexistent image MUST stay failing
                    updated["phase"] = "Pending"
                    updated["ready"] = False
                    updated["restarts"] = 0
                    for c in updated["containers"]:
                        c["ready"] = False
                        c["state"] = "waiting"
                        c["reason"] = "ImagePullBackOff"
                        c["message"] = f"Back-off pulling image '{image}' (simulated pull failure)"
                        c["image"] = image
                        c["resources"] = resources
                    self.logs[(namespace, updated["name"])] = (
                        f"No container logs available: failed to pull image '{image}' (simulated)."
                    )
                    new_pods.append(updated)
                    continue
                updated["phase"] = "Running"
                updated["ready"] = True
                updated["node"] = updated.get("node") or "ip-10-0-1-21.ec2.internal"
                updated["restarts"] = 0
                for c in updated["containers"]:
                    c["ready"] = True
                    c["state"] = "running"
                    c["reason"] = "Running"
                    c["message"] = "Container recovered after approved remediation (simulated)."
                    c["restart_count"] = 0
                    c["image"] = image
                    c["resources"] = resources
                    c["last_terminated"] = None
                self.logs[(namespace, updated["name"])] = (
                    f"INFO: Starting '{name}' with image {image}\n"
                    f"INFO: Configuration verified healthy (simulated).\n"
                    f"INFO: GET /health 200 OK\n"
                )
                new_pods.append(updated)
            else:
                new_pods.append(pod)
        self.pods[namespace] = new_pods
        self.events.setdefault(namespace, []).append(
            {
                "type": "Warning" if image_invalid else "Normal",
                "reason": "Failed" if image_invalid else "DeploymentUpdated",
                "message": (
                    f"Failed to pull image '{image}': manifest unknown (simulated)."
                    if image_invalid
                    else f"Deployment '{name}' patched and rolled out successfully (simulated)."
                ),
                "involved_object": name,
                "count": 1,
                "timestamp": now,
            }
        )


_MOCK_STATE = _MockClusterState()


def reset_mock_cluster() -> None:
    """Reset the simulated cluster back to the 4 initial failure scenarios."""
    _MOCK_STATE.reset()


class KubernetesClusterClient:
    """Unified wrapper over official Kubernetes Python client and Mock mode."""

    def __init__(self, settings: Settings | None = None, rbac: RBACGuard | None = None):
        self.settings = settings or get_settings()
        self.rbac = rbac or RBACGuard(self.settings)
        self.mode = (self.settings.k8s_mode or "mock").lower().strip()
        self._core_api = None
        self._apps_api = None
        self._custom_api = None
        self._remediation_apps_api = None
        self.is_mock = self.mode == "mock"

        if not self.is_mock:
            self._init_real_clients()

    @property
    def data_source(self) -> str:
        return "mock" if self.is_mock else "kubernetes"

    def _init_real_clients(self) -> None:
        from kubernetes import client, config

        def _load(kubeconfig_path: str) -> client.ApiClient:
            api_client = client.ApiClient()
            if self.mode == "incluster":
                config.load_incluster_config(client_configuration=api_client.configuration)
                return api_client
            if self.mode == "kubeconfig":
                config.load_kube_config(
                    config_file=kubeconfig_path or None,
                    client_configuration=api_client.configuration,
                )
                return api_client
            # auto mode: try incluster first, then kubeconfig
            try:
                config.load_incluster_config(client_configuration=api_client.configuration)
            except Exception:
                config.load_kube_config(
                    config_file=kubeconfig_path or None,
                    client_configuration=api_client.configuration,
                )
            return api_client

        discovery_client = _load(self.settings.kubeconfig_path)
        self._core_api = client.CoreV1Api(discovery_client)
        self._apps_api = client.AppsV1Api(discovery_client)
        self._custom_api = client.CustomObjectsApi(discovery_client)

        if self.settings.remediation_kubeconfig_path:
            rem_client = _load(self.settings.remediation_kubeconfig_path)
            self._remediation_apps_api = client.AppsV1Api(rem_client)
        elif self.settings.remediation_token_path:
            # Load a separate in-cluster ServiceAccount token (e.g. k8s-ops-remediator)
            # so discovery stays strictly read-only under k8s-ops-discovery.
            from pathlib import Path

            rem_token = Path(self.settings.remediation_token_path).read_text(encoding="utf-8").strip()
            rem_cfg = client.Configuration()
            rem_cfg.host = discovery_client.configuration.host
            rem_cfg.ssl_ca_cert = discovery_client.configuration.ssl_ca_cert
            rem_cfg.verify_ssl = discovery_client.configuration.verify_ssl
            rem_cfg.api_key = {"authorization": f"Bearer {rem_token}"}
            self._remediation_apps_api = client.AppsV1Api(client.ApiClient(rem_cfg))
        else:
            self._remediation_apps_api = self._apps_api

    def list_namespaces(self) -> List[str]:
        if self.is_mock:
            return [ns for ns in _MOCK_STATE.namespaces if self.rbac.can_discover(ns).allowed]
        try:
            resp = self._core_api.list_namespace()
            names = [ns.metadata.name for ns in resp.items]
            return [ns for ns in names if self.rbac.can_discover(ns).allowed]
        except Exception as exc:
            # Never swallow 401 Unauthorized — surface authentication errors clearly!
            if getattr(exc, "status", None) == 401:
                raise PermissionError(
                    "Kubernetes API returned 401 Unauthorized. Ensure the KubeOps EC2 IAM Role "
                    "is added to EKS Access Entries (or aws-auth ConfigMap) with least-privilege permissions."
                ) from exc
            # Least-privilege namespace-scoped ServiceAccounts get 403 on cluster-wide
            # list_namespace(). Fall back to configured READONLY_NAMESPACES.
            logger.warning(
                "Cluster-wide list_namespace() denied or unavailable (%s); falling back to READONLY_NAMESPACES.",
                exc,
            )
            return list(self.rbac.readonly_namespaces)

    def list_deployments(self, namespace: str) -> List[Dict[str, Any]]:
        decision = self.rbac.can_discover(namespace)
        if not decision.allowed:
            raise PermissionError(decision.reason)

        if self.is_mock:
            results = []
            for (ns, name), dep in _MOCK_STATE.deployments.items():
                if ns != namespace:
                    continue
                pods = [p for p in _MOCK_STATE.pods.get(ns, []) if p["deployment"] == name]
                desired = dep["spec"].get("replicas", 1)
                ready_count = sum(1 for p in pods if p.get("ready"))
                containers = dep["spec"]["template"]["spec"]["containers"]
                results.append(
                    {
                        "name": name,
                        "namespace": ns,
                        "replicas": desired,
                        "ready_replicas": ready_count,
                        "available_replicas": ready_count,
                        "image": containers[0]["image"] if containers else "",
                        "resources": containers[0].get("resources", {}) if containers else {},
                        "labels": dep["metadata"].get("labels", {}),
                    }
                )
            return results

        resp = self._apps_api.list_namespaced_deployment(namespace=namespace)
        results = []
        for item in resp.items:
            containers = item.spec.template.spec.containers or []
            primary = containers[0] if containers else None
            resources = {}
            if primary and primary.resources:
                resources = {
                    "requests": dict(primary.resources.requests or {}),
                    "limits": dict(primary.resources.limits or {}),
                }
            results.append(
                {
                    "name": item.metadata.name,
                    "namespace": item.metadata.namespace,
                    "replicas": item.spec.replicas or 0,
                    "ready_replicas": item.status.ready_replicas or 0,
                    "available_replicas": item.status.available_replicas or 0,
                    "generation": item.metadata.generation,
                    "observed_generation": item.status.observed_generation,
                    "image": primary.image if primary else "",
                    "resources": resources,
                    "labels": dict(item.metadata.labels or {}),
                }
            )
        return results

    def get_deployment_manifest(self, namespace: str, name: str) -> Dict[str, Any]:
        decision = self.rbac.can_discover(namespace)
        if not decision.allowed:
            raise PermissionError(decision.reason)

        if self.is_mock:
            dep = _MOCK_STATE.deployments.get((namespace, name))
            if not dep:
                raise KeyError(f"Deployment '{namespace}/{name}' not found.")
            return sanitize_manifest_dict(deepcopy(dep))

        from kubernetes.client import ApiClient

        dep = self._apps_api.read_namespaced_deployment(name=name, namespace=namespace)
        raw = ApiClient().sanitize_for_serialization(dep)
        return sanitize_manifest_dict(raw)

    def list_pods(self, namespace: str) -> List[Dict[str, Any]]:
        decision = self.rbac.can_discover(namespace)
        if not decision.allowed:
            raise PermissionError(decision.reason)

        if self.is_mock:
            return deepcopy(_MOCK_STATE.pods.get(namespace, []))

        # Build ReplicaSet -> Deployment map from ownerReferences (never trust `app` labels first)
        rs_to_deployment: Dict[str, str] = {}
        try:
            rs_resp = self._apps_api.list_namespaced_replica_set(namespace=namespace)
            for rs in rs_resp.items or []:
                for owner in rs.metadata.owner_references or []:
                    if owner.kind == "Deployment" and owner.name:
                        rs_to_deployment[rs.metadata.name] = owner.name
                        break
        except Exception as exc:
            logger.warning("Unable to list ReplicaSets in '%s' for ownerReference resolution: %s", namespace, exc)

        resp = self._core_api.list_namespaced_pod(namespace=namespace)
        pods: List[Dict[str, Any]] = []
        for pod in resp.items:
            owner_refs = pod.metadata.owner_references or []
            deployment_name = ""
            labels = dict(pod.metadata.labels or {})

            for owner in owner_refs:
                if owner.kind == "Deployment" and owner.name:
                    deployment_name = owner.name
                    break
                if owner.kind == "ReplicaSet" and owner.name:
                    deployment_name = rs_to_deployment.get(owner.name, "")
                    if not deployment_name and "-" in owner.name:
                        deployment_name = "-".join(owner.name.split("-")[:-1])
                    break

            if not deployment_name and not owner_refs:
                deployment_name = labels.get("app") or labels.get("app.kubernetes.io/name") or ""

            is_terminating = bool(getattr(pod.metadata, "deletion_timestamp", None))

            spec_resources = {}
            for c in pod.spec.containers or []:
                spec_resources[c.name] = {
                    "requests": dict((c.resources.requests if c.resources else None) or {}),
                    "limits": dict((c.resources.limits if c.resources else None) or {}),
                }

            containers: List[Dict[str, Any]] = []
            total_restarts = 0
            all_ready = True
            for cs in pod.status.container_statuses or []:
                total_restarts += cs.restart_count or 0
                if not cs.ready:
                    all_ready = False
                state_name = "unknown"
                reason = ""
                message = ""
                if cs.state.waiting:
                    state_name = "waiting"
                    reason = cs.state.waiting.reason or ""
                    message = cs.state.waiting.message or ""
                elif cs.state.running:
                    state_name = "running"
                    reason = "Running"
                elif cs.state.terminated:
                    state_name = "terminated"
                    reason = cs.state.terminated.reason or ""
                    message = cs.state.terminated.message or ""

                last_terminated = None
                if cs.last_state and cs.last_state.terminated:
                    last_terminated = {
                        "reason": cs.last_state.terminated.reason or "",
                        "exit_code": cs.last_state.terminated.exit_code,
                        "message": cs.last_state.terminated.message or "",
                    }
                containers.append(
                    {
                        "name": cs.name,
                        "image": cs.image,
                        "ready": bool(cs.ready),
                        "state": state_name,
                        "reason": reason,
                        "message": message,
                        "restart_count": cs.restart_count or 0,
                        "last_terminated": last_terminated,
                        "resources": spec_resources.get(cs.name, {"requests": {}, "limits": {}}),
                    }
                )

            if not containers:
                all_ready = False
                for c in pod.spec.containers or []:
                    containers.append(
                        {
                            "name": c.name,
                            "image": c.image,
                            "ready": False,
                            "state": "waiting",
                            "reason": pod.status.phase or "Pending",
                            "message": "",
                            "restart_count": 0,
                            "last_terminated": None,
                            "resources": spec_resources.get(c.name, {"requests": {}, "limits": {}}),
                        }
                    )

            pods.append(
                {
                    "name": pod.metadata.name,
                    "namespace": pod.metadata.namespace,
                    "deployment": deployment_name,
                    "phase": pod.status.phase or "Unknown",
                    "node": pod.spec.node_name or "",
                    "ready": all_ready and (pod.status.phase == "Running"),
                    "terminating": is_terminating,
                    "restarts": total_restarts,
                    "containers": containers,
                    "created_at": pod.metadata.creation_timestamp.isoformat() if pod.metadata.creation_timestamp else "",
                }
            )
        return pods

    def list_services(self, namespace: str) -> List[Dict[str, Any]]:
        decision = self.rbac.can_discover(namespace)
        if not decision.allowed:
            raise PermissionError(decision.reason)

        if self.is_mock:
            return deepcopy(_MOCK_STATE.services.get(namespace, []))

        resp = self._core_api.list_namespaced_service(namespace=namespace)
        return [
            {
                "name": svc.metadata.name,
                "namespace": svc.metadata.namespace,
                "type": svc.spec.type,
                "cluster_ip": svc.spec.cluster_ip or "",
                "ports": [p.port for p in (svc.spec.ports or [])],
            }
            for svc in resp.items
        ]

    def list_events(self, namespace: str) -> List[Dict[str, Any]]:
        decision = self.rbac.can_discover(namespace)
        if not decision.allowed:
            raise PermissionError(decision.reason)

        if self.is_mock:
            return deepcopy(_MOCK_STATE.events.get(namespace, []))

        resp = self._core_api.list_namespaced_event(namespace=namespace)
        events = []
        for ev in resp.items:
            ts = ev.last_timestamp or ev.event_time or ev.first_timestamp
            events.append(
                {
                    "type": ev.type or "Normal",
                    "reason": ev.reason or "",
                    "message": redact_text(ev.message or ""),
                    "involved_object": ev.involved_object.name if ev.involved_object else "",
                    "count": ev.count or 1,
                    "timestamp": ts.isoformat() if ts else "",
                }
            )
        return events

    def get_pod_logs(self, namespace: str, pod_name: str, container: Optional[str] = None, tail_lines: int = 100) -> str:
        decision = self.rbac.can_discover(namespace)
        if not decision.allowed:
            raise PermissionError(decision.reason)

        if self.is_mock:
            text = _MOCK_STATE.logs.get((namespace, pod_name), "No logs recorded for this simulated pod.")
            return redact_text(text)

        kwargs: Dict[str, Any] = {"name": pod_name, "namespace": namespace, "tail_lines": tail_lines}
        if container:
            kwargs["container"] = container

        current_logs = ""
        current_err = ""
        try:
            current_logs = self._core_api.read_namespaced_pod_log(**kwargs) or ""
        except Exception as exc:
            current_err = str(exc)

        # For CrashLoopBackOff / OOMKilled pods, the root cause is usually in the
        # PREVIOUS terminated container's logs rather than the newly restarted one.
        previous_logs = ""
        try:
            prev_kwargs = dict(kwargs, previous=True)
            previous_logs = self._core_api.read_namespaced_pod_log(**prev_kwargs) or ""
        except Exception:
            previous_logs = ""

        if previous_logs and current_logs:
            return redact_text(
                f"--- PREVIOUS CONTAINER LOGS ---\n{previous_logs.strip()}\n\n"
                f"--- CURRENT CONTAINER LOGS ---\n{current_logs.strip()}"
            )
        if previous_logs:
            return redact_text(f"--- PREVIOUS CONTAINER LOGS ---\n{previous_logs.strip()}")
        if current_logs:
            return redact_text(current_logs)
        return f"Unable to fetch logs for {namespace}/{pod_name}: {current_err or 'no logs available'}"

    def get_metrics_server_pods(self, namespace: str) -> Dict[str, Any]:
        """Query Kubernetes Metrics Server if installed (optional)."""
        if self.is_mock:
            return {
                "available": False,
                "source": "none",
                "reason": "Mock mode active; Kubernetes Metrics Server is not queried.",
                "pods": {},
            }
        try:
            data = self._custom_api.list_namespaced_custom_object(
                group="metrics.k8s.io",
                version="v1beta1",
                namespace=namespace,
                plural="pods",
            )
            pods: Dict[str, Dict[str, float]] = {}
            for item in data.get("items", []):
                pod_name = item.get("metadata", {}).get("name", "")
                cpu_m = 0.0
                mem_mi = 0.0
                for c in item.get("containers", []):
                    usage = c.get("usage", {})
                    raw_cpu = str(usage.get("cpu", "0"))
                    raw_mem = str(usage.get("memory", "0"))
                    if raw_cpu.endswith("n"):
                        cpu_m += float(raw_cpu[:-1]) / 1_000_000
                    elif raw_cpu.endswith("u"):
                        cpu_m += float(raw_cpu[:-1]) / 1_000
                    elif raw_cpu.endswith("m"):
                        cpu_m += float(raw_cpu[:-1])
                    if raw_mem.endswith("Ki"):
                        mem_mi += float(raw_mem[:-2]) / 1024
                    elif raw_mem.endswith("Mi"):
                        mem_mi += float(raw_mem[:-2])
                if pod_name:
                    pods[pod_name] = {"cpu_millicores": round(cpu_m, 2), "memory_mi": round(mem_mi, 2)}
            return {"available": True, "source": "metrics-server", "reason": "ok", "pods": pods}
        except Exception as exc:
            return {"available": False, "source": "none", "reason": f"Metrics Server unavailable: {exc}", "pods": {}}

    def dry_run_patch_deployment(
        self,
        namespace: str,
        name: str,
        patch_body: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Run a server-side dry run (`dry_run='All'`) without mutating cluster state."""
        decision = self.rbac.can_remediate(namespace=namespace, resource_kind="Deployment", verb="patch")
        if not decision.allowed:
            raise PermissionError(decision.reason)

        if self.is_mock:
            current = _MOCK_STATE.deployments.get((namespace, name))
            if not current:
                raise KeyError(f"Deployment '{namespace}/{name}' not found.")
            annotations = (current.get("metadata") or {}).get("annotations") or {}
            return {
                "status": "dry_run_ok",
                "namespace": namespace,
                "name": name,
                "revision": str(annotations.get("deployment.kubernetes.io/revision", "1")),
                "dry_run": "All",
                "data_source": "mock",
            }

        resp = self._remediation_apps_api.patch_namespaced_deployment(
            name=name, namespace=namespace, body=patch_body, dry_run="All"
        )
        annotations = (getattr(resp, "metadata", None) and resp.metadata.annotations) or {}
        return {
            "status": "dry_run_ok",
            "namespace": namespace,
            "name": name,
            "revision": str(annotations.get("deployment.kubernetes.io/revision", "")),
            "dry_run": "All",
            "data_source": "kubernetes",
        }

    def patch_deployment(
        self,
        namespace: str,
        name: str,
        patch_body: Dict[str, Any],
        dry_run: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Apply a controlled patch (or server-side dry_run='All') to a Deployment."""
        decision = self.rbac.can_remediate(namespace=namespace, resource_kind="Deployment", verb="patch")
        if not decision.allowed:
            raise PermissionError(decision.reason)

        if self.is_mock:
            current = _MOCK_STATE.deployments.get((namespace, name))
            if not current:
                raise KeyError(f"Deployment '{namespace}/{name}' not found.")
            annotations = (current.get("metadata") or {}).get("annotations") or {}
            rev = str(annotations.get("deployment.kubernetes.io/revision", "1"))
            if dry_run == "All":
                return {
                    "status": "dry_run_ok",
                    "namespace": namespace,
                    "name": name,
                    "revision": rev,
                    "dry_run": "All",
                    "data_source": "mock",
                }
            patched = _deep_merge(current, patch_body)
            new_rev = str(int(rev) + 1) if rev.isdigit() else "2"
            patched.setdefault("metadata", {}).setdefault("annotations", {})[
                "deployment.kubernetes.io/revision"
            ] = new_rev
            _MOCK_STATE.mark_deployment_remediated(namespace, name, patched)
            return {
                "status": "patched",
                "namespace": namespace,
                "name": name,
                "revision": new_rev,
                "data_source": "mock",
            }

        kwargs: Dict[str, Any] = {"name": name, "namespace": namespace, "body": patch_body}
        if dry_run:
            kwargs["dry_run"] = dry_run
        resp = self._remediation_apps_api.patch_namespaced_deployment(**kwargs)
        annotations = (getattr(resp, "metadata", None) and resp.metadata.annotations) or {}
        rev = str(annotations.get("deployment.kubernetes.io/revision", ""))
        return {
            "status": "dry_run_ok" if dry_run == "All" else "patched",
            "namespace": namespace,
            "name": name,
            "revision": rev,
            "dry_run": dry_run or "",
            "data_source": "kubernetes",
        }

    def check_service_health(self, namespace: str, service_name: str, port: int = 5000, path: str = "/health") -> str:
        """Probe an in-cluster Service health endpoint (best effort)."""
        if self.is_mock:
            pods = [p for p in _MOCK_STATE.pods.get(namespace, []) if p.get("deployment") == service_name]
            if pods and all(p.get("ready") for p in pods):
                return "healthy (200 OK - simulated)"
            return "unhealthy (pods not ready - simulated)"

        url = f"http://{service_name}.{namespace}.svc.cluster.local:{port}{path}"
        try:
            with httpx.Client(timeout=3.0) as client:
                resp = client.get(url)
                if 200 <= resp.status_code < 300:
                    return f"healthy ({resp.status_code})"
                return f"unhealthy ({resp.status_code})"
        except Exception as exc:
            return f"unreachable ({exc})"

    def get_sanitized_env_preview(self, namespace: str, deployment_name: str) -> List[Dict[str, Any]]:
        manifest = self.get_deployment_manifest(namespace, deployment_name)
        containers = manifest.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])
        if not containers:
            return []
        return sanitize_container_env(containers[0].get("env", []))
