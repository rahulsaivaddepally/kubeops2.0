"""Agent 2: Diagnostics Agent.

Analyzes actual discovery evidence to identify Kubernetes failures:
- CrashLoopBackOff
- ImagePullBackOff (and ErrImagePull)
- Pending
- OOMKilled

Assigns severity, explains root cause with supporting evidence, and optionally
enriches the explanation using the configured LLMService.
"""

import logging
from typing import Any, Dict, List

from app.services.llm_service import LLMService

logger = logging.getLogger(__name__)


class DiagnosticsAgent:
    """Identifies root causes of Kubernetes workload failures from evidence."""

    name = "diagnostics_agent"

    def __init__(self, llm_service: LLMService | None = None):
        self.llm = llm_service or LLMService()

    def run(self, discovery: Dict[str, Any]) -> Dict[str, Any]:
        namespace = discovery["namespace"]
        pods = discovery.get("pods", [])
        events = discovery.get("events", [])
        pod_logs = discovery.get("pod_logs", {})

        incidents: List[Dict[str, Any]] = []
        incident_index: Dict[tuple[str, str, str], Dict[str, Any]] = {}
        llm_warnings: List[str] = []

        for pod in pods:
            pod_name = pod["name"]
            deployment_name = pod.get("deployment") or pod_name
            logs = pod_logs.get(pod_name, "")
            pod_events = [
                e for e in events
                if e.get("involved_object") == pod_name or e.get("involved_object") == deployment_name
            ]

            detected = self._classify_pod(pod, pod_events, logs)
            if not detected:
                continue

            # Deduplicate identical failures across multiple replicas of the same Deployment
            dedup_key = (deployment_name, detected["container_name"], detected["failure_type"])
            if dedup_key in incident_index:
                existing = incident_index[dedup_key]
                existing["affected_pods"].append(pod_name)
                count = len(existing["affected_pods"])
                affected_detail = f"Affected pods ({count}): {', '.join(existing['affected_pods'])}"
                existing["evidence"] = [
                    ev for ev in existing["evidence"] if ev.get("source") != "affected_pods"
                ] + [{"source": "affected_pods", "detail": affected_detail}]
                continue

            llm_result = self.llm.explain_incident(
                failure_type=detected["failure_type"],
                deployment_name=deployment_name,
                pod_name=pod_name,
                root_cause=detected["root_cause"],
                evidence=detected["evidence"],
            )
            if llm_result.get("warning"):
                llm_warnings.append(llm_result["warning"])

            incident = {
                "namespace": namespace,
                "deployment_name": deployment_name,
                "pod_name": pod_name,
                "affected_pods": [pod_name],
                "container_name": detected["container_name"],
                "failure_type": detected["failure_type"],
                "severity": detected["severity"],
                "root_cause": detected["root_cause"],
                "ai_explanation": llm_result["explanation"],
                "ai_provider": llm_result["provider"],
                "evidence": detected["evidence"],
                "status": "open",
            }
            incident_index[dedup_key] = incident
            incidents.append(incident)

        logger.info("[%s] Identified %d incident(s) in namespace '%s'", self.name, len(incidents), namespace)
        return {
            "agent": self.name,
            "incidents": incidents,
            "warnings": llm_warnings,
            "ai_provider": self.llm.provider,
        }

    def _classify_pod(
        self,
        pod: Dict[str, Any],
        pod_events: List[Dict[str, Any]],
        logs: str,
    ) -> Dict[str, Any] | None:
        containers = pod.get("containers", [])
        warning_events = [e for e in pod_events if e.get("type") == "Warning"]

        for container in containers:
            c_name = container.get("name", "")
            reason = str(container.get("reason") or "")
            message = str(container.get("message") or "")
            last_term = container.get("last_terminated") or {}
            last_reason = str(last_term.get("reason") or "")
            last_exit_code = last_term.get("exit_code")
            restarts = int(container.get("restart_count") or 0)

            evidence: List[Dict[str, Any]] = []

            # 1. Check OOMKilled first (often appears under CrashLoopBackOff waiting state).
            # Require a CURRENT failure (container not ready) AND an explicit OOM reason;
            # never flag healthy recovered pods or plain SIGKILL/exit-137 shutdowns as OOM.
            is_currently_failing = (not container.get("ready")) or (
                container.get("state") in ("waiting", "terminated")
            )
            has_oom_reason = (
                last_reason == "OOMKilled"
                or reason == "OOMKilled"
                or any(e.get("reason") == "OOMKilling" for e in warning_events)
            )
            if is_currently_failing and has_oom_reason:
                mem_limit = (container.get("resources", {}).get("limits", {}) or {}).get("memory", "not set")
                evidence.append(
                    {"source": "container_status", "detail": f"last_terminated.reason={last_reason or 'OOMKilled'}, exit_code={last_exit_code}, restarts={restarts}"}
                )
                evidence.append({"source": "resource_limit", "detail": f"Configured memory limit: {mem_limit}"})
                for ev in warning_events[:2]:
                    evidence.append({"source": f"event:{ev.get('reason')}", "detail": ev.get("message", "")})
                if logs:
                    evidence.append({"source": "container_logs", "detail": logs.strip()[:400]})
                return {
                    "container_name": c_name,
                    "failure_type": "OOMKilled",
                    "severity": "critical",
                    "root_cause": (
                        f"Container '{c_name}' exceeded its memory limit ({mem_limit}) and was killed by the kernel (exit code 137)."
                    ),
                    "evidence": evidence,
                }

            # 2. Check ImagePullBackOff / ErrImagePull
            if reason in ("ImagePullBackOff", "ErrImagePull") or "pull image" in message.lower():
                image = container.get("image", "unknown")
                evidence.append({"source": "container_status", "detail": f"state=waiting, reason={reason}, image={image}"})
                for ev in warning_events[:2]:
                    evidence.append({"source": f"event:{ev.get('reason')}", "detail": ev.get("message", "")})
                return {
                    "container_name": c_name,
                    "failure_type": "ImagePullBackOff",
                    "severity": "high",
                    "root_cause": f"Failed to pull container image '{image}' (invalid tag, typo, or registry auth error).",
                    "evidence": evidence,
                }

            # 3. Check CrashLoopBackOff
            if reason == "CrashLoopBackOff" or (not container.get("ready") and restarts >= 2 and last_reason == "Error"):
                evidence.append(
                    {"source": "container_status", "detail": f"reason={reason}, restarts={restarts}, last_exit_code={last_exit_code}"}
                )
                if last_term.get("message"):
                    evidence.append({"source": "last_terminated", "detail": last_term["message"]})
                for ev in warning_events[:2]:
                    evidence.append({"source": f"event:{ev.get('reason')}", "detail": ev.get("message", "")})
                if logs:
                    evidence.append({"source": "container_logs", "detail": logs.strip()[:400]})
                return {
                    "container_name": c_name,
                    "failure_type": "CrashLoopBackOff",
                    "severity": "high",
                    "root_cause": (
                        f"Container '{c_name}' repeatedly exits after startup (exit code {last_exit_code}, {restarts} restarts)."
                    ),
                    "evidence": evidence,
                }

            # 3b. Check CreateContainerConfigError / InvalidImageName (common in multi-service apps)
            if reason in ("CreateContainerConfigError", "InvalidImageName"):
                evidence.append({"source": "container_status", "detail": f"state=waiting, reason={reason}, message={message}"})
                for ev in warning_events[:2]:
                    evidence.append({"source": f"event:{ev.get('reason')}", "detail": ev.get("message", "")})
                return {
                    "container_name": c_name,
                    "failure_type": reason,
                    "severity": "high",
                    "root_cause": message or f"Container '{c_name}' failed to start due to {reason}.",
                    "evidence": evidence,
                }

        # 4. Check Pending (unscheduled pod)
        if pod.get("phase") == "Pending" or any(e.get("reason") == "FailedScheduling" for e in warning_events):
            c_name = containers[0]["name"] if containers else ""
            evidence = [{"source": "pod_status", "detail": f"phase={pod.get('phase')}, node='{pod.get('node') or 'unassigned'}'"}]
            for ev in warning_events[:2]:
                evidence.append({"source": f"event:{ev.get('reason')}", "detail": ev.get("message", "")})
            reqs = (containers[0].get("resources", {}).get("requests", {}) if containers else {}) or {}
            if reqs:
                evidence.append({"source": "resource_requests", "detail": f"cpu={reqs.get('cpu', 'unset')}, memory={reqs.get('memory', 'unset')}"})
            return {
                "container_name": c_name,
                "failure_type": "Pending",
                "severity": "high",
                "root_cause": (
                    "Pod cannot be scheduled onto any cluster node due to insufficient CPU/memory requests or an unsatisfiable nodeSelector."
                ),
                "evidence": evidence,
            }

        return None
