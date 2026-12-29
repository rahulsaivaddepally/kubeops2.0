"""Agent 3: Capacity Agent.

Analyzes CPU & memory requests/limits and reads optional Prometheus metrics
(and Kubernetes Metrics Server when running against a real cluster).
ALWAYS distinguishes clearly between `"actual"` metrics and `"estimate"` values.
"""

import logging
from typing import Any, Dict, List

from app.config import get_settings
from app.kubernetes.cluster_client import KubernetesClusterClient
from app.security.policy_engine import parse_cpu_millicores, parse_memory_mi
from app.services.prometheus_service import PrometheusService

logger = logging.getLogger(__name__)


def _select_container(pod: Dict[str, Any], preferred_name: str | None) -> Dict[str, Any]:
    containers = pod.get("containers") or []
    if preferred_name:
        for c in containers:
            if c.get("name") == preferred_name:
                return c
    return containers[0] if containers else {}


class CapacityAgent:
    """Evaluates resource requests, limits, and live metrics to suggest right-sizing."""

    name = "capacity_agent"

    def __init__(
        self,
        cluster_client: KubernetesClusterClient,
        prometheus_service: PrometheusService | None = None,
        max_memory_limit_mi: int | None = None,
    ):
        self.client = cluster_client
        self.prometheus = prometheus_service or PrometheusService()
        settings = getattr(cluster_client, "settings", None) or get_settings()
        self.max_memory_limit_mi = (
            max_memory_limit_mi if max_memory_limit_mi is not None else settings.max_memory_limit_mi
        )

    def run(self, discovery: Dict[str, Any], diagnostics: Dict[str, Any]) -> Dict[str, Any]:
        namespace = discovery["namespace"]
        incidents = diagnostics.get("incidents", [])
        incidents_by_dep = {i["deployment_name"]: i for i in incidents}
        incidents_by_pod = {i["pod_name"]: i for i in incidents}

        # Try Prometheus first (optional), then Kubernetes Metrics Server (optional).
        # Note: standard CPU autoscaling/v2 HPA specifically requires metrics-server (`metrics.k8s.io`).
        prom_metrics = self.prometheus.get_namespace_pod_metrics(namespace)
        ms_metrics = self.client.get_metrics_server_pods(namespace)

        active_metrics_source = (
            "prometheus"
            if prom_metrics["available"]
            else ("metrics-server" if ms_metrics["available"] else "none")
        )
        metrics_by_pod = prom_metrics["pods"] if prom_metrics["available"] else ms_metrics["pods"]
        settings = getattr(self.client, "settings", None) or get_settings()
        max_replicas = int(getattr(settings, "max_replicas", 4))
        hpa_recommendations: List[Dict[str, Any]] = []

        recommendations: List[Dict[str, Any]] = []
        for pod in discovery.get("pods", []):
            dep = pod.get("deployment", pod["name"])
            incident = incidents_by_pod.get(pod["name"]) or incidents_by_dep.get(dep)
            failure_type = incident["failure_type"] if incident else None
            target_c_name = incident.get("container_name") if incident else None
            container = _select_container(pod, target_c_name)

            resources = container.get("resources") or {}
            reqs = resources.get("requests") or {}
            limits = resources.get("limits") or {}

            cur_cpu_req = parse_cpu_millicores(reqs.get("cpu"))
            cur_cpu_lim = parse_cpu_millicores(limits.get("cpu"))
            cur_mem_req = parse_memory_mi(reqs.get("memory"))
            cur_mem_lim = parse_memory_mi(limits.get("memory"))

            live = metrics_by_pod.get(pod["name"])

            constraints: List[str] = []
            if cur_cpu_req is None or cur_mem_req is None:
                constraints.append("Missing CPU or memory requests.")
            if cur_cpu_lim is None or cur_mem_lim is None:
                constraints.append("Missing CPU or memory limits.")
            if cur_cpu_req and cur_cpu_req >= 4000:
                constraints.append(f"Very high CPU request ({cur_cpu_req}m) may prevent scheduling on EKS worker nodes.")
            if cur_mem_req and cur_mem_req >= 8192:
                constraints.append(f"Very high memory request ({cur_mem_req}Mi) may prevent scheduling on EKS worker nodes.")
            if failure_type == "OOMKilled":
                constraints.append(f"OOMKilled detected with current memory limit {limits.get('memory', 'unset')}.")

            can_increase_memory = True
            recommended_block: Dict[str, Any] | None = None

            # Decide recommended resources — explicitly label actual vs estimate
            if failure_type == "OOMKilled" and cur_mem_lim is not None and cur_mem_lim >= self.max_memory_limit_mi:
                data_type = "actual" if live else "estimate"
                can_increase_memory = False
                basis = (
                    f"Cannot recommend a memory increase: current limit ({cur_mem_lim}Mi) already meets or "
                    f"exceeds MAX_MEMORY_LIMIT_MI policy ({self.max_memory_limit_mi}Mi). Manual review or "
                    f"policy update required."
                )
                constraints.append(basis)
            elif live:
                data_type = "actual"
                actual_cpu = live.get("cpu_millicores", 0)
                actual_mem = live.get("memory_mi", 0)
                rec_cpu_req = max(50, int(actual_cpu * 1.25))
                rec_cpu_lim = max(200, int(actual_cpu * 2.0))
                rec_mem_req = max(64, int(actual_mem * 1.25))
                rec_mem_lim = max(128, int(actual_mem * 1.8))

                if failure_type == "OOMKilled":
                    min_above_current = (cur_mem_lim * 2) if cur_mem_lim else 256
                    rec_mem_lim = min(max(rec_mem_lim, min_above_current), self.max_memory_limit_mi)
                    if cur_mem_lim is not None and rec_mem_lim <= cur_mem_lim:
                        can_increase_memory = False
                    else:
                        rec_mem_req = min(rec_mem_lim, max(cur_mem_req or 128, rec_mem_req, rec_mem_lim // 2))
                        basis = (
                            f"Computed from actual {active_metrics_source} usage ({actual_cpu}m CPU, "
                            f"{actual_mem}Mi memory), raised strictly above OOM limit ({cur_mem_lim}Mi) "
                            f"and capped by policy ({self.max_memory_limit_mi}Mi)."
                        )
                        recommended_block = {
                            "cpu_request": f"{max(cur_cpu_req or 0, rec_cpu_req)}m",
                            "cpu_limit": f"{max(cur_cpu_lim or 0, rec_cpu_lim)}m",
                            "memory_request": f"{rec_mem_req}Mi",
                            "memory_limit": f"{rec_mem_lim}Mi",
                            "cpu_request_m": max(cur_cpu_req or 0, rec_cpu_req),
                            "cpu_limit_m": max(cur_cpu_lim or 0, rec_cpu_lim),
                            "memory_request_mi": rec_mem_req,
                            "memory_limit_mi": rec_mem_lim,
                        }
                else:
                    basis = f"Computed from actual {active_metrics_source} usage ({actual_cpu}m CPU, {actual_mem}Mi memory)."
                    recommended_block = {
                        "cpu_request": f"{rec_cpu_req}m",
                        "cpu_limit": f"{rec_cpu_lim}m",
                        "memory_request": f"{rec_mem_req}Mi",
                        "memory_limit": f"{rec_mem_lim}Mi",
                        "cpu_request_m": rec_cpu_req,
                        "cpu_limit_m": rec_cpu_lim,
                        "memory_request_mi": rec_mem_req,
                        "memory_limit_mi": rec_mem_lim,
                    }
            else:
                data_type = "estimate"
                if failure_type == "OOMKilled":
                    base_lim = max(cur_mem_lim or 128, 128)
                    rec_mem_lim = min(base_lim * 4, self.max_memory_limit_mi)
                    if cur_mem_lim is not None and rec_mem_lim <= cur_mem_lim:
                        rec_mem_lim = min(cur_mem_lim * 2, self.max_memory_limit_mi)
                    rec_mem_req = min(rec_mem_lim, max(cur_mem_req or 128, rec_mem_lim // 2))
                    rec_cpu_req = cur_cpu_req or 100
                    rec_cpu_lim = max(cur_cpu_lim or 300, rec_cpu_req)
                    basis = (
                        f"Conservative estimate because no live metrics source was available; "
                        f"raised strictly above OOM limit ({cur_mem_lim}Mi) within policy max ({self.max_memory_limit_mi}Mi)."
                    )
                elif failure_type == "Pending":
                    rec_cpu_req = 100
                    rec_cpu_lim = 300
                    rec_mem_req = 128
                    rec_mem_lim = 256
                    basis = "Standard starter estimate because pod is unscheduled and exceeds worker node capacity."
                else:
                    rec_cpu_req = min(cur_cpu_req or 100, 200)
                    rec_cpu_lim = min(max(cur_cpu_lim or 250, rec_cpu_req), 500)
                    rec_mem_req = min(cur_mem_req or 128, 256)
                    rec_mem_lim = min(max(cur_mem_lim or 256, rec_mem_req), 512)
                    basis = "Baseline estimate derived from Deployment spec (no Prometheus/Metrics Server data available)."

                recommended_block = {
                    "cpu_request": f"{rec_cpu_req}m",
                    "cpu_limit": f"{rec_cpu_lim}m",
                    "memory_request": f"{rec_mem_req}Mi",
                    "memory_limit": f"{rec_mem_lim}Mi",
                    "cpu_request_m": rec_cpu_req,
                    "cpu_limit_m": rec_cpu_lim,
                    "memory_request_mi": rec_mem_req,
                    "memory_limit_mi": rec_mem_lim,
                }

            # FR-06 / AC-04: Advisory autoscaling/v2 HPA recommendation ONLY when metrics-server
            # responds AND CPU requests are configured. Prometheus alone does NOT satisfy HPA!
            if not ms_metrics["available"]:
                if prom_metrics["available"]:
                    hpa_advice = {
                        "available": False,
                        "status": "evidence_unavailable",
                        "action": "none",
                        "usage_numbers": None,
                        "reason": (
                            "Prometheus alone does not make standard CPU HPA work; "
                            "metrics-server (metrics.k8s.io) is unavailable. No autoscaling action taken."
                        ),
                        "manifest": None,
                    }
                else:
                    hpa_advice = {
                        "available": False,
                        "status": "evidence_unavailable",
                        "action": "none",
                        "usage_numbers": None,
                        "reason": (
                            "Evidence unavailable: neither metrics-server (metrics.k8s.io) nor Prometheus "
                            "is responding. No usage-based HPA recommendation or autoscaling action taken."
                        ),
                        "manifest": None,
                    }
            elif cur_cpu_req is None:
                hpa_advice = {
                    "available": False,
                    "status": "missing_cpu_request",
                    "action": "none",
                    "usage_numbers": None,
                    "reason": (
                        "Cannot recommend CPU-based autoscaling/v2 HPA because container "
                        f"'{container.get('name', '')}' has no CPU request configured."
                    ),
                    "manifest": None,
                }
            else:
                ms_usage = ms_metrics["pods"].get(pod["name"])
                hpa_manifest = {
                    "apiVersion": "autoscaling/v2",
                    "kind": "HorizontalPodAutoscaler",
                    "metadata": {"name": f"{dep}-hpa", "namespace": namespace},
                    "spec": {
                        "scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": dep},
                        "minReplicas": 1,
                        "maxReplicas": max(1, min(max_replicas, 4)),
                        "metrics": [
                            {
                                "type": "Resource",
                                "resource": {
                                    "name": "cpu",
                                    "target": {"type": "Utilization", "averageUtilization": 70},
                                },
                            }
                        ],
                    },
                }
                hpa_advice = {
                    "available": True,
                    "status": "advisory_ready",
                    "action": "advisory_only",
                    "usage_numbers": ms_usage,
                    "reason": (
                        "metrics-server (metrics.k8s.io) responded and CPU requests are defined. "
                        "Advisory autoscaling/v2 HPA manifest generated (NOT applied automatically)."
                    ),
                    "manifest": hpa_manifest,
                }
            hpa_recommendations.append({"deployment": dep, "container": container.get("name", ""), **hpa_advice})

            recommendations.append(
                {
                    "deployment": dep,
                    "pod": pod["name"],
                    "container": container.get("name", ""),
                    "data_type": data_type,
                    "metrics_source": active_metrics_source,
                    "actual_usage": live if live else None,
                    "can_increase_memory": can_increase_memory,
                    "hpa_advice": hpa_advice,
                    "current": {
                        "cpu_request_m": cur_cpu_req,
                        "cpu_limit_m": cur_cpu_lim,
                        "memory_request_mi": cur_mem_req,
                        "memory_limit_mi": cur_mem_lim,
                    },
                    "recommended": recommended_block,
                    "constraints": constraints,
                    "basis": basis,
                }
            )

        logger.info(
            "[%s] Analyzed %d pod(s) (metrics_source=%s, metrics_server_available=%s)",
            self.name,
            len(recommendations),
            active_metrics_source,
            ms_metrics["available"],
        )
        return {
            "agent": self.name,
            "prometheus_available": prom_metrics["available"],
            "prometheus_reason": prom_metrics.get("reason", ""),
            "metrics_server_available": ms_metrics["available"],
            "metrics_server_reason": ms_metrics.get("reason", ""),
            "metrics_source": active_metrics_source,
            "hpa_recommendations": hpa_recommendations,
            "pod_analyses": recommendations,
        }
