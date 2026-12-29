"""Agent 1: Discovery Agent.

Collects real Kubernetes state (namespaces, deployments, pods, services, events,
container statuses, logs, and CPU/memory requests & limits) through the
KubernetesClusterClient. Never modifies the cluster and never fabricates data.
"""

import logging
from typing import Any, Dict, List, Optional

from app.kubernetes.cluster_client import KubernetesClusterClient

logger = logging.getLogger(__name__)


class DiscoveryAgent:
    """Discovers workloads, events, logs, and resource specs in a namespace."""

    name = "discovery_agent"

    def __init__(self, cluster_client: KubernetesClusterClient):
        self.client = cluster_client

    def run(self, namespace: str, target_deployment: Optional[str] = None) -> Dict[str, Any]:
        logger.info("[%s] Discovering resources in namespace '%s' (target=%s)", self.name, namespace, target_deployment)

        namespaces = self.client.list_namespaces()
        deployments = self.client.list_deployments(namespace)
        pods = self.client.list_pods(namespace)
        services = self.client.list_services(namespace)
        events = self.client.list_events(namespace)

        if target_deployment:
            deployments = [d for d in deployments if d["name"] == target_deployment]
            if not deployments:
                raise LookupError(f"Deployment '{target_deployment}' not found in namespace '{namespace}'.")
            pods = [p for p in pods if p["deployment"] == target_deployment]
            pod_names = {p["name"] for p in pods}
            events = [
                e for e in events
                if e.get("involved_object") in pod_names or e.get("involved_object") == target_deployment
            ]

        # Collect manifests (sanitized) for each deployment so downstream agents see real YAML.
        manifests: Dict[str, Dict[str, Any]] = {}
        for dep in deployments:
            try:
                manifests[dep["name"]] = self.client.get_deployment_manifest(namespace, dep["name"])
            except Exception as exc:
                logger.warning("[%s] Unable to read manifest for %s/%s: %s", self.name, namespace, dep["name"], exc)

        # Collect logs for unhealthy or restarting pods (and first healthy pod if none failing)
        pod_logs: Dict[str, str] = {}
        for pod in pods:
            needs_logs = (not pod.get("ready")) or pod.get("restarts", 0) > 0 or len(pods) <= 5
            if needs_logs:
                primary_container = pod["containers"][0]["name"] if pod.get("containers") else None
                pod_logs[pod["name"]] = self.client.get_pod_logs(
                    namespace=namespace,
                    pod_name=pod["name"],
                    container=primary_container,
                    tail_lines=80,
                )

        # Extract resource requests/limits summary clearly
        resource_configs: List[Dict[str, Any]] = []
        for pod in pods:
            for container in pod.get("containers", []):
                resource_configs.append(
                    {
                        "deployment": pod.get("deployment", ""),
                        "pod": pod["name"],
                        "container": container["name"],
                        "image": container.get("image", ""),
                        "requests": container.get("resources", {}).get("requests", {}),
                        "limits": container.get("resources", {}).get("limits", {}),
                    }
                )

        return {
            "agent": self.name,
            "data_source": self.client.data_source,
            "is_mock": self.client.is_mock,
            "namespaces": namespaces,
            "namespace": namespace,
            "deployments": deployments,
            "pods": pods,
            "services": services,
            "events": events,
            "pod_logs": pod_logs,
            "manifests": manifests,
            "resource_configs": resource_configs,
        }
