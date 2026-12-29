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

from app.rag.retriever import TroubleshootingRetriever
from app.services.llm_service import LLMService

logger = logging.getLogger(__name__)


class DiagnosticsAgent:
    """Identifies root causes of Kubernetes workload failures from evidence."""

    name = "diagnostics_agent"

    def __init__(
        self,
        llm_service: LLMService | None = None,
        retriever: TroubleshootingRetriever | None = None,
    ):
        self.llm = llm_service or LLMService()
        self.retriever = retriever or TroubleshootingRetriever()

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

            guides = self.retriever.retrieve(
                query=f"{detected['failure_type']} {detected['root_cause']}",
                top_k=1,
            )
            cited_guide = guides[0] if guides else None
            enriched_evidence = list(detected["evidence"])
            if cited_guide:
                enriched_evidence.append(
                    {
                        "source": f"guide:{cited_guide['guide_id']}",
                        "detail": f"{cited_guide['title']} ({cited_guide['source_path']}, score={cited_guide['score']})",
                    }
                )

            incident = {
                "namespace": namespace,
                "deployment_name": deployment_name,
                "pod_name": pod_name,
                "affected_pods": [pod_name],
                "container_name": detected["container_name"],
                "failure_type": detected["failure_type"],
                "severity": detected["severity"],
                "confidence": detected.get("confidence", "medium"),
                "abstained": bool(detected.get("abstained", False)),
                "root_cause": detected["root_cause"],
                "ai_explanation": llm_result["explanation"],
                "ai_provider": llm_result["provider"],
                "cited_guide": cited_guide,
                "evidence": enriched_evidence,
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

            # 3. Check CrashLoopBackOff (symptom -> derive root cause from exit code, logs, probe events)
            if reason == "CrashLoopBackOff" or (not container.get("ready") and restarts >= 2 and last_reason == "Error"):
                evidence.append(
                    {"source": "container_status", "detail": f"reason={reason}, restarts={restarts}, last_exit_code={last_exit_code}"}
                )
                if last_term.get("message"):
                    evidence.append({"source": "last_terminated", "detail": last_term["message"]})
                for ev in warning_events[:3]:
                    evidence.append({"source": f"event:{ev.get('reason')}", "detail": ev.get("message", "")})
                if logs:
                    evidence.append({"source": "container_logs", "detail": logs.strip()[:400]})
                root_cause, confidence, abstained = self._analyze_crashloop_evidence(
                    c_name=c_name,
                    exit_code=last_exit_code,
                    restarts=restarts,
                    last_message=str(last_term.get("message") or ""),
                    warning_events=warning_events,
                    logs=logs,
                )
                return {
                    "container_name": c_name,
                    "failure_type": "CrashLoopBackOff",
                    "severity": "high",
                    "confidence": confidence,
                    "abstained": abstained,
                    "root_cause": root_cause,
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

            # 3c. Check Running pod whose container is NOT Ready (e.g. failing readiness probe)
            if (
                pod.get("phase") == "Running"
                and container.get("state") == "running"
                and not container.get("ready")
            ):
                probe_events = [
                    e for e in warning_events
                    if e.get("reason") == "Unhealthy"
                    or "readiness probe" in str(e.get("message") or "").lower()
                    or "liveness probe" in str(e.get("message") or "").lower()
                ]
                evidence.append(
                    {
                        "source": "container_status",
                        "detail": f"phase=Running, state=running, ready=False, restarts={restarts}",
                    }
                )
                for ev in (probe_events or warning_events)[:3]:
                    evidence.append({"source": f"event:{ev.get('reason')}", "detail": ev.get("message", "")})
                if logs:
                    evidence.append({"source": "container_logs", "detail": logs.strip()[:400]})
                if probe_events:
                    probe_msg = str(probe_events[0].get("message") or "")
                    root_cause = (
                        f"Container '{c_name}' is Running but failing readiness checks: {probe_msg}"
                    )
                    confidence = "high"
                else:
                    root_cause = (
                        f"Container '{c_name}' is Running but not Ready (no probe failure event recorded yet; "
                        f"abstaining from root-cause guess)."
                    )
                    confidence = "low"
                return {
                    "container_name": c_name,
                    "failure_type": "ReadinessProbeFailed",
                    "severity": "high",
                    "confidence": confidence,
                    "abstained": not bool(probe_events),
                    "root_cause": root_cause,
                    "evidence": evidence,
                }

        # 4. Check Pending (unscheduled pod) — derive cause strictly from FailedScheduling events
        if pod.get("phase") == "Pending" or any(e.get("reason") == "FailedScheduling" for e in warning_events):
            c_name = containers[0]["name"] if containers else ""
            evidence = [{"source": "pod_status", "detail": f"phase={pod.get('phase')}, node='{pod.get('node') or 'unassigned'}'"}]
            sched_events = [e for e in warning_events if e.get("reason") == "FailedScheduling"]
            for ev in (sched_events or warning_events)[:3]:
                evidence.append({"source": f"event:{ev.get('reason')}", "detail": ev.get("message", "")})
            reqs = (containers[0].get("resources", {}).get("requests", {}) if containers else {}) or {}
            if reqs:
                evidence.append({"source": "resource_requests", "detail": f"cpu={reqs.get('cpu', 'unset')}, memory={reqs.get('memory', 'unset')}"})
            root_cause, confidence, abstained = self._analyze_pending_evidence(sched_events)
            return {
                "container_name": c_name,
                "failure_type": "Pending",
                "severity": "high",
                "confidence": confidence,
                "abstained": abstained,
                "root_cause": root_cause,
                "evidence": evidence,
            }

        return None

    @staticmethod
    def _analyze_pending_evidence(sched_events: List[Dict[str, Any]]) -> tuple[str, str, bool]:
        """Derive Pending root cause strictly from FailedScheduling event text, or abstain."""
        if not sched_events:
            return (
                "Abstaining: pod is Pending but no FailedScheduling event evidence is available yet.",
                "low",
                True,
            )
        combined = " ".join(str(e.get("message") or "") for e in sched_events).lower()
        causes: List[str] = []
        if "persistentvolumeclaim" in combined or "unbound immediate" in combined or "pvc" in combined:
            causes.append("unbound PersistentVolumeClaim (PVC) blocking scheduling")
        if "untolerated taint" in combined or "had taint" in combined:
            causes.append("node taint without a matching toleration")
        if "node affinity/selector" in combined or "nodeselector" in combined:
            causes.append("unsatisfiable nodeSelector or node affinity constraint")
        if "insufficient cpu" in combined:
            causes.append("insufficient allocatable CPU on cluster nodes")
        if "insufficient memory" in combined:
            causes.append("insufficient allocatable memory on cluster nodes")
        if "exceeded quota" in combined or "resourcequota" in combined:
            causes.append("namespace ResourceQuota limit exceeded")
        if "didn't have free ports" in combined or "hostport" in combined:
            causes.append("requested hostPort unavailable on cluster nodes")

        if causes:
            return (
                f"Pod cannot be scheduled due to FailedScheduling evidence: {'; '.join(causes)}.",
                "high",
                False,
            )
        sample_msg = str(sched_events[0].get("message") or "").strip()[:220]
        return (
            f"Abstaining: FailedScheduling event does not match a known constraint pattern ('{sample_msg}').",
            "low",
            True,
        )

    @staticmethod
    def _analyze_crashloop_evidence(
        c_name: str,
        exit_code: Any,
        restarts: int,
        last_message: str,
        warning_events: List[Dict[str, Any]],
        logs: str,
    ) -> tuple[str, str, bool]:
        """Distinguish CrashLoopBackOff symptom from evidence-backed root cause."""
        text_logs = (logs or "").lower()
        last_msg_l = (last_message or "").lower()
        probe_msgs = [
            str(e.get("message") or "")
            for e in warning_events
            if e.get("reason") == "Unhealthy" or "liveness probe" in str(e.get("message") or "").lower()
        ]
        clues: List[str] = []

        if "crash_on_start=true" in text_logs or "crash_on_start=true" in last_msg_l:
            clues.append("startup flag CRASH_ON_START=true explicitly triggered exit in container logs")
        if any(k in text_logs for k in ("connection refused", "could not connect", "econnrefused")):
            clues.append("downstream dependency connection failure found in logs")
        if any(k in text_logs for k in ("modulenotfounderror", "importerror", "cannot find module")):
            clues.append("missing runtime module/dependency reported in logs")
        if any(k in text_logs for k in ("keyerror", "missing required env", "environment variable")):
            clues.append("missing or invalid environment configuration reported in logs")
        if "permission denied" in text_logs or "permissionerror" in text_logs:
            clues.append("filesystem or OS permission denied error in logs")
        if "address already in use" in text_logs or "eaddrinuse" in text_logs:
            clues.append("port already in use error in logs")
        if probe_msgs:
            clues.append(f"liveness probe failure event recorded ({probe_msgs[0][:140]})")

        if clues:
            return (
                f"CrashLoopBackOff on '{c_name}' (exit code {exit_code}, {restarts} restarts) — root cause: "
                f"{'; '.join(clues)}.",
                "high",
                False,
            )
        if exit_code in (126, 127):
            return (
                f"CrashLoopBackOff on '{c_name}' (exit code {exit_code}, {restarts} restarts) — command/entrypoint "
                "is missing or not executable (medium confidence; no log snippet matched).",
                "medium",
                False,
            )
        return (
            f"Abstaining on root cause: CrashLoopBackOff on '{c_name}' is only a restart symptom "
            f"(exit code {exit_code}, {restarts} restarts) and logs/events contain insufficient evidence "
            "to identify the underlying cause.",
            "low",
            True,
        )
