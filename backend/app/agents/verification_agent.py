"""Agent 6: Verification Agent.

Verifies whether a remediated deployment actually recovered by polling until
the rollout is observed and ready (or `verification_timeout_seconds` elapses):
- Deployment rollout replica status & observedGeneration
- Non-terminating pod phases and container readiness
- Container restart counts
- Application health endpoint (`/health`) when a Service exists

Generates a concise, evidence-based recovery report.
"""

import logging
import time
from typing import Any, Dict, List

from app.config import get_settings
from app.kubernetes.cluster_client import KubernetesClusterClient

logger = logging.getLogger(__name__)


class VerificationAgent:
    """Confirms post-remediation recovery and produces a recovery report."""

    name = "verification_agent"

    def __init__(
        self,
        cluster_client: KubernetesClusterClient,
        timeout_seconds: float | None = None,
        poll_interval_seconds: float = 1.0,
    ):
        self.client = cluster_client
        settings = getattr(cluster_client, "settings", None) or get_settings()
        self.timeout_seconds = (
            float(timeout_seconds)
            if timeout_seconds is not None
            else float(getattr(settings, "verification_timeout_seconds", 180))
        )
        self.poll_interval_seconds = max(0.01, float(poll_interval_seconds))

    def run(self, namespace: str, deployment_names: List[str]) -> Dict[str, Any]:
        deadline = time.monotonic() + max(0.0, self.timeout_seconds)
        snapshots: Dict[str, Dict[str, Any]] = {}

        while True:
            deployments = {d["name"]: d for d in self.client.list_deployments(namespace)}
            pods = self.client.list_pods(namespace)
            services = {s["name"]: s for s in self.client.list_services(namespace)}

            all_ready_now = True
            for dep_name in deployment_names:
                dep = deployments.get(dep_name)
                # Ignore pods currently terminating from the old ReplicaSet rollout
                dep_pods = [
                    p for p in pods
                    if p.get("deployment") == dep_name and not p.get("terminating", False)
                ]
                desired = int(dep.get("replicas", 0)) if dep else 0
                ready_replicas = int(dep.get("ready_replicas", 0)) if dep else 0
                generation = dep.get("generation") if dep else None
                observed_gen = dep.get("observed_generation") if dep else None
                rollout_observed = (
                    True
                    if (generation is None or observed_gen is None)
                    else int(observed_gen) >= int(generation)
                )
                deployment_ready = rollout_observed and desired > 0 and ready_replicas >= desired
                pods_ok = bool(dep_pods) and all(
                    p.get("ready") and p.get("phase") == "Running" for p in dep_pods
                )
                resolved = deployment_ready and pods_ok
                if not resolved:
                    all_ready_now = False

                snapshots[dep_name] = {
                    "dep_pods": dep_pods,
                    "desired": desired,
                    "ready_replicas": ready_replicas,
                    "deployment_ready": deployment_ready,
                    "resolved": resolved,
                    "service": services.get(dep_name),
                }

            if all_ready_now or time.monotonic() >= deadline:
                break
            time.sleep(min(self.poll_interval_seconds, max(0.01, deadline - time.monotonic())))

        results: List[Dict[str, Any]] = []
        all_resolved = True

        for dep_name in deployment_names:
            snap = snapshots[dep_name]
            dep_pods = snap["dep_pods"]
            desired = snap["desired"]
            ready_replicas = snap["ready_replicas"]
            deployment_ready = snap["deployment_ready"]
            resolved = snap["resolved"]
            svc = snap["service"]

            pods_status = [
                {
                    "name": p["name"],
                    "phase": p.get("phase"),
                    "ready": bool(p.get("ready")),
                    "restarts": int(p.get("restarts", 0)),
                    "node": p.get("node", ""),
                }
                for p in dep_pods
            ]
            restart_counts = {p["name"]: int(p.get("restarts", 0)) for p in dep_pods}

            health_status = "no_service_configured"
            endpoint_healthy = True
            if svc:
                port = (svc.get("ports") or [5000])[0]
                health_status = str(
                    self.client.check_service_health(namespace, dep_name, port=port, path="/health")
                )[:255]
                endpoint_healthy = health_status.lower().startswith("healthy")

            is_simulated = bool(getattr(self.client, "is_mock", False))
            resolved = bool(resolved and endpoint_healthy)
            if not resolved:
                all_resolved = False

            sim_tag = " [SIMULATED - mock mode]" if is_simulated else ""
            if resolved:
                report = (
                    f"RECOVERY CONFIRMED{sim_tag}: Deployment '{namespace}/{dep_name}' is healthy "
                    f"({ready_replicas}/{desired} replicas ready). All active pods are Running and Ready; "
                    f"health check status: {health_status}."
                )
            else:
                reason_bits = []
                if not deployment_ready or ready_replicas < desired:
                    reason_bits.append(f"rollout not ready ({ready_replicas}/{desired})")
                if svc and not endpoint_healthy:
                    reason_bits.append(f"health endpoint check failed ({health_status})")
                detail = "; ".join(reason_bits) or "pods not ready"
                report = (
                    f"RECOVERY INCOMPLETE{sim_tag}: Deployment '{namespace}/{dep_name}' failed verification "
                    f"({detail}) after polling up to {int(self.timeout_seconds)}s. Review pod statuses and logs."
                )

            results.append(
                {
                    "namespace": namespace,
                    "deployment_name": dep_name,
                    "deployment_ready": deployment_ready,
                    "ready_replicas": ready_replicas,
                    "desired_replicas": desired,
                    "pods_status": pods_status,
                    "restart_counts": restart_counts,
                    "health_check_status": health_status,
                    "endpoint_healthy": endpoint_healthy,
                    "simulated": is_simulated,
                    "resolved": resolved,
                    "recovery_report": report,
                }
            )

        logger.info(
            "[%s] Verified %d deployment(s) in '%s' (all_resolved=%s)",
            self.name,
            len(results),
            namespace,
            all_resolved,
        )
        return {
            "agent": self.name,
            "namespace": namespace,
            "all_resolved": all_resolved,
            "verifications": results,
        }
