"""LangGraph multi-agent workflow orchestrator.

Pipeline:
    Discovery Agent
        -> Diagnostics Agent
        -> Capacity Agent
        -> Manifest Agent
        -> Policy Agent
        -> Human Approval Gate (pauses & persists state in PostgreSQL)
        -> Controlled Remediation (via isolated RemediationExecutor)
        -> Verification Agent
        -> Final Report

Safety guarantees:
- The LLM NEVER executes shell commands or Kubernetes mutations.
- The graph pauses at `human_approval` and persists `state_snapshot` to the database
  so an operator can approve/reject safely even after a server restart.
"""

import logging
from typing import Any, Dict, List, Optional
import uuid

from langgraph.graph import END, StateGraph
from sqlalchemy.orm import Session

from app.agents.capacity_agent import CapacityAgent
from app.agents.diagnostics_agent import DiagnosticsAgent
from app.agents.discovery_agent import DiscoveryAgent
from app.agents.manifest_agent import ManifestAgent
from app.agents.policy_agent import PolicyAgent
from app.agents.verification_agent import VerificationAgent
from app.config import Settings, get_settings
from app.database.models import (
    ApprovalRecord,
    DetectedIncident,
    DiagnosticReport,
    Operator,
    Recommendation,
    RemediationRecord,
    VerificationRecord,
)
from app.kubernetes.cluster_client import KubernetesClusterClient
from app.orchestrator.state import OperationsState
from app.security.policy_engine import PolicyEngine
from app.security.rbac import RBACGuard
from app.security.remediation_executor import RemediationExecutor
from app.services.audit_service import record_audit_event
from app.services.llm_service import LLMService
from app.services.prometheus_service import PrometheusService

logger = logging.getLogger(__name__)


class OperationsWorkflowOrchestrator:
    """Builds and runs the LangGraph state machine with DB-backed pause/resume."""

    def __init__(
        self,
        settings: Settings | None = None,
        cluster_client: KubernetesClusterClient | None = None,
    ):
        self.settings = settings or get_settings()
        self.rbac = RBACGuard(self.settings)
        self.policy_engine = PolicyEngine(settings=self.settings, rbac=self.rbac)
        self.cluster_client = cluster_client or KubernetesClusterClient(settings=self.settings, rbac=self.rbac)
        self.prometheus = PrometheusService(settings=self.settings)
        self.llm = LLMService(settings=self.settings)

        # Six specialized agents
        self.discovery_agent = DiscoveryAgent(self.cluster_client)
        self.diagnostics_agent = DiagnosticsAgent(self.llm)
        self.capacity_agent = CapacityAgent(self.cluster_client, self.prometheus)
        self.manifest_agent = ManifestAgent(settings=self.settings)
        self.policy_agent = PolicyAgent(self.policy_engine)
        self.verification_agent = VerificationAgent(self.cluster_client)

        # Isolated remediation executor (only component allowed to patch Deployments)
        self.remediation_executor = RemediationExecutor(
            cluster_client=self.cluster_client,
            rbac=self.rbac,
            policy=self.policy_engine,
        )

        self.analysis_graph = self._build_analysis_graph()

    def _build_analysis_graph(self):
        graph = StateGraph(OperationsState)
        graph.add_node("discovery", self._node_discovery)
        graph.add_node("diagnostics", self._node_diagnostics)
        graph.add_node("capacity", self._node_capacity)
        graph.add_node("manifest", self._node_manifest)
        graph.add_node("policy", self._node_policy)
        graph.add_node("human_approval", self._node_pause_for_approval)
        graph.add_node("final_report", self._node_final_report)

        graph.set_entry_point("discovery")
        graph.add_edge("discovery", "diagnostics")
        graph.add_edge("diagnostics", "capacity")
        graph.add_edge("capacity", "manifest")
        graph.add_edge("manifest", "policy")
        graph.add_conditional_edges(
            "policy",
            self._route_after_policy,
            {
                "await_approval": "human_approval",
                "finalize": "final_report",
            },
        )
        graph.add_edge("human_approval", END)
        graph.add_edge("final_report", END)
        return graph.compile()

    # ---- LangGraph nodes ----

    def _node_discovery(self, state: OperationsState) -> Dict[str, Any]:
        discovery = self.discovery_agent.run(
            namespace=state["namespace"],
            target_deployment=state.get("target_deployment"),
        )
        return {"discovery": discovery, "status": "discovering"}

    def _node_diagnostics(self, state: OperationsState) -> Dict[str, Any]:
        diagnostics = self.diagnostics_agent.run(state["discovery"])
        return {"diagnostics": diagnostics, "status": "diagnosing"}

    def _node_capacity(self, state: OperationsState) -> Dict[str, Any]:
        capacity = self.capacity_agent.run(state["discovery"], state["diagnostics"])
        return {"capacity": capacity, "status": "analyzing_capacity"}

    def _node_manifest(self, state: OperationsState) -> Dict[str, Any]:
        manifest = self.manifest_agent.run(state["discovery"], state["diagnostics"], state["capacity"])
        return {"manifest": manifest, "status": "generating_manifests"}

    def _node_policy(self, state: OperationsState) -> Dict[str, Any]:
        policy = self.policy_agent.run(state["manifest"])
        return {"policy": policy, "status": "validating_policy"}

    @staticmethod
    def _route_after_policy(state: OperationsState) -> str:
        proposals = state.get("policy", {}).get("validated_proposals", [])
        actionable = [p for p in proposals if p.get("policy_passed")]
        return "await_approval" if actionable else "finalize"

    @staticmethod
    def _node_pause_for_approval(state: OperationsState) -> Dict[str, Any]:
        return {
            "status": "awaiting_approval",
            "approval_status": "awaiting_approval",
            "final_report": (
                "Diagnosis, capacity analysis, YAML recommendation, and security policy checks completed. "
                "Workflow is paused waiting for explicit human approval before any cluster modification."
            ),
        }

    @staticmethod
    def _node_final_report(state: OperationsState) -> Dict[str, Any]:
        incidents = state.get("diagnostics", {}).get("incidents", [])
        proposals = state.get("policy", {}).get("validated_proposals", [])
        manual_actions = state.get("manifest", {}).get("manual_actions", [])
        verification = state.get("verification") or {}
        approval_status = state.get("approval_status", "not_required")

        if not incidents:
            summary = f"No failures detected in namespace '{state['namespace']}'. Workloads appear healthy."
            status = "healthy"
        elif approval_status == "rejected":
            summary = f"Remediation rejected by operator '{state.get('approval_decision_by')}'. No cluster changes applied."
            status = "rejected"
        elif verification:
            all_ok = verification.get("all_resolved", False)
            status = "resolved" if all_ok else "partially_resolved"
            reports = [v.get("recovery_report", "") for v in verification.get("verifications", [])]
            summary = " ".join(reports) or "Verification finished."
        elif proposals and not any(p.get("policy_passed") for p in proposals):
            summary = (
                f"Found {len(incidents)} incident(s), but proposed changes were blocked by security/RBAC policy. "
                "Human review required — no remediation scheduled."
            )
            status = "policy_blocked"
        elif manual_actions and not proposals:
            summary = (
                f"Found {len(incidents)} incident(s) requiring manual action; no automatic patch was proposed. "
                "Review diagnosis evidence."
            )
            status = "manual_action_required"
        else:
            summary = f"Workflow finished with {len(incidents)} incident(s) detected."
            status = "completed"

        return {"status": status, "final_report": summary}

    # ---- Public orchestration entrypoints persisted to PostgreSQL ----

    def run_diagnosis(
        self,
        db: Session,
        namespace: str,
        target_deployment: Optional[str] = None,
        requested_by: str = "platform-operator",
    ) -> DiagnosticReport:
        """Execute Agents 1-5 via LangGraph, persist state, and pause for human approval."""
        decision = self.rbac.can_discover(namespace)
        if not decision.allowed:
            record_audit_event(
                db, requested_by, "diagnosis_denied", "Namespace", namespace, namespace, "denied", {"reason": decision.reason}
            )
            raise PermissionError(decision.reason)

        thread_id = f"ops-{uuid.uuid4().hex[:12]}"
        initial_state: OperationsState = {
            "thread_id": thread_id,
            "namespace": namespace,
            "target_deployment": target_deployment,
            "requested_by": requested_by,
            "status": "running",
            "errors": [],
        }

        try:
            final_state = self.analysis_graph.invoke(initial_state)
        except (LookupError, PermissionError):
            raise
        except Exception as exc:
            from app.security.sanitizer import redact_text

            safe_err = redact_text(str(exc))
            report = DiagnosticReport(
                thread_id=thread_id,
                namespace=namespace,
                target_deployment=target_deployment,
                requested_by=requested_by,
                status="api_unavailable",
                data_source=self.cluster_client.data_source,
                ai_provider=self.llm.provider,
                summary=f"Degraded state: Kubernetes API call failed during diagnosis — {safe_err}",
                prometheus_available=False,
                state_snapshot={"status": "api_unavailable", "api_available": False, "error": safe_err},
            )
            db.add(report)
            db.commit()
            db.refresh(report)
            record_audit_event(
                db, requested_by, "diagnosis_api_error", "Namespace", namespace, namespace, "error", {"error": safe_err}
            )
            return report
        discovery = final_state.get("discovery", {})
        diagnostics = final_state.get("diagnostics", {})
        capacity = final_state.get("capacity", {})
        validated = final_state.get("policy", {}).get("validated_proposals", [])

        report = DiagnosticReport(
            thread_id=thread_id,
            namespace=namespace,
            target_deployment=target_deployment,
            requested_by=requested_by,
            status=final_state.get("status", "completed"),
            data_source=discovery.get("data_source", self.cluster_client.data_source),
            ai_provider=diagnostics.get("ai_provider", self.llm.provider),
            summary=final_state.get("final_report", ""),
            prometheus_available=bool(capacity.get("prometheus_available", False)),
            state_snapshot=dict(final_state),
        )
        db.add(report)
        db.flush()

        # Persist detected incidents
        incident_map: Dict[str, DetectedIncident] = {}
        for inc in diagnostics.get("incidents", []):
            row = DetectedIncident(
                report_id=report.id,
                namespace=inc["namespace"],
                deployment_name=inc["deployment_name"],
                pod_name=inc["pod_name"],
                container_name=inc.get("container_name", ""),
                failure_type=inc["failure_type"],
                severity=inc["severity"],
                root_cause=inc["root_cause"],
                ai_explanation=inc.get("ai_explanation", ""),
                evidence=inc.get("evidence", []),
                status="open",
            )
            db.add(row)
            db.flush()
            incident_map[inc["deployment_name"]] = row

        # Persist recommendations (old vs proposed YAML + policy checks)
        # First supersede older pending recommendations for the same target(s)
        supersede_query = db.query(Recommendation).filter(
            Recommendation.namespace == namespace,
            Recommendation.approval_status == "pending",
        )
        if target_deployment:
            supersede_query = supersede_query.filter(Recommendation.resource_name == target_deployment)
        else:
            proposal_names = [prop["resource_name"] for prop in validated]
            if proposal_names:
                supersede_query = supersede_query.filter(Recommendation.resource_name.in_(proposal_names))
        superseded_count = supersede_query.update({"approval_status": "superseded"}, synchronize_session="fetch")
        if superseded_count:
            logger.info("Superseded %d older pending recommendation(s) in namespace '%s'.", superseded_count, namespace)

        for prop in validated:
            linked_inc = incident_map.get(prop["resource_name"])
            policy_passed = bool(prop.get("policy_passed", False))
            dry_run_passed = False
            dry_run_message = "skipped (policy blocked)"
            if policy_passed and prop.get("patch_json"):
                try:
                    dry_resp = self.cluster_client.dry_run_patch_deployment(
                        namespace=prop["namespace"],
                        name=prop["resource_name"],
                        patch_body=prop["patch_json"],
                    )
                    dry_run_passed = True
                    dry_run_message = f"passed ({dry_resp.get('status')}, source={dry_resp.get('data_source')})"
                except Exception as exc:
                    dry_run_passed = False
                    dry_run_message = f"failed: {exc}"[:255]
                    policy_passed = False
                    prop["policy_violations"] = list(prop.get("policy_violations") or []) + [
                        {"rule": "DRY_RUN_FAILED", "severity": "critical", "message": dry_run_message}
                    ]

            rec = Recommendation(
                report_id=report.id,
                incident_id=linked_inc.id if linked_inc else None,
                namespace=prop["namespace"],
                resource_kind=prop.get("resource_kind", "Deployment"),
                resource_name=prop["resource_name"],
                summary=prop.get("summary", ""),
                old_yaml=prop.get("old_yaml", ""),
                proposed_yaml=prop.get("proposed_yaml", ""),
                diff_text=prop.get("diff_text", ""),
                patch_json=prop.get("patch_json", {}),
                changes_explanation=prop.get("changes_explanation", []),
                capacity_analysis=prop.get("capacity_analysis", {}),
                policy_passed=policy_passed,
                policy_violations=prop.get("policy_violations", []),
                policy_warnings=prop.get("policy_warnings", []),
                dry_run_passed=dry_run_passed,
                dry_run_message=dry_run_message,
                approval_status="pending" if policy_passed else "blocked_by_policy",
            )
            db.add(rec)

        db.commit()
        db.refresh(report)

        record_audit_event(
            db,
            actor=requested_by,
            action="diagnosis_completed",
            resource_type="DiagnosticReport",
            resource_name=str(report.id),
            namespace=namespace,
            outcome="success",
            details={
                "thread_id": thread_id,
                "status": report.status,
                "incidents": len(diagnostics.get("incidents", [])),
                "recommendations": len(validated),
                "superseded_previous": superseded_count,
                "data_source": report.data_source,
            },
        )
        return report

    def approve_and_resume(
        self,
        db: Session,
        recommendation_id: int,
        operator_name: str,
        comment: str = "",
        async_verify: bool = False,
    ) -> Dict[str, Any]:
        """Atomically claim approval, execute controlled remediation, and verify recovery."""
        rec = db.query(Recommendation).filter(Recommendation.id == recommendation_id).first()
        if not rec:
            raise LookupError(f"Recommendation #{recommendation_id} not found.")
        if rec.approval_status != "pending":
            raise ValueError(f"Recommendation #{recommendation_id} is '{rec.approval_status}' and cannot be approved.")
        if not rec.policy_passed:
            raise PermissionError("Cannot approve a recommendation that failed security policy validation.")

        operator = self._get_or_create_operator(db, operator_name)

        # Atomic conditional UPDATE prevents double-execution under concurrent requests
        claimed = (
            db.query(Recommendation)
            .filter(
                Recommendation.id == recommendation_id,
                Recommendation.approval_status == "pending",
            )
            .update({"approval_status": "approved"}, synchronize_session="fetch")
        )
        if claimed == 0:
            db.rollback()
            raise ValueError(f"Recommendation #{recommendation_id} is no longer pending and cannot be approved.")

        approval = ApprovalRecord(
            recommendation_id=rec.id,
            operator_id=operator.id,
            operator_name=str(operator_name)[:120],
            decision="approved",
            comment=comment,
        )
        db.add(approval)
        db.commit()
        db.refresh(approval)
        db.refresh(rec)

        record_audit_event(
            db,
            actor=operator_name,
            action="recommendation_approved",
            resource_type=rec.resource_kind,
            resource_name=rec.resource_name,
            namespace=rec.namespace,
            outcome="allowed",
            details={"recommendation_id": rec.id, "comment": comment},
        )

        # Execute remediation via the isolated RemediationExecutor
        rem_result = self.remediation_executor.execute_approved_recommendation(
            db=db,
            recommendation=rec,
            actor=f"executor(approved_by={operator_name})"[:255],
        )

        report = db.query(DiagnosticReport).filter(DiagnosticReport.id == rec.report_id).first()
        prior_state = dict(report.state_snapshot or {}) if report else {}
        accumulated_rems = list(prior_state.get("remediation_results") or [])
        accumulated_rems.append(rem_result)

        saved_verifications: List[Dict[str, Any]] = []
        if rem_result["status"] == "succeeded":
            prior_state.update(
                {
                    "namespace": rec.namespace,
                    "approval_status": "approved",
                    "approval_decision_by": operator_name,
                    "approval_comment": comment,
                    "remediation_results": accumulated_rems,
                }
            )
            if async_verify:
                import threading
                from app.database import session as db_session_mod

                prior_state["verification_state"] = "verifying"
                if report:
                    report.status = "verifying"
                    report.summary = (
                        f"Patch applied to '{rec.namespace}/{rem_result['name']}'. "
                        f"Verification polling in background (up to {int(self.verification_agent.timeout_seconds)}s)..."
                    )
                    prior_state["status"] = "verifying"
                    prior_state["final_report"] = report.summary
                    report.state_snapshot = prior_state
                db.commit()

                def _bg_verify() -> None:
                    bg_db = db_session_mod.SessionLocal()
                    try:
                        self._run_and_persist_verification(
                            db=bg_db,
                            report_id=rec.report_id,
                            recommendation_id=rec.id,
                            incident_id=rec.incident_id,
                            namespace=rec.namespace,
                            deployment_name=rem_result["name"],
                        )
                    finally:
                        bg_db.close()

                threading.Thread(target=_bg_verify, daemon=True, name=f"verify-rec-{rec.id}").start()
                return {
                    "recommendation_id": rec.id,
                    "approval_id": approval.id,
                    "remediation": rem_result,
                    "verification": [],
                    "verification_state": "verifying",
                    "report_id": rec.report_id,
                    "report_status": "verifying",
                    "final_report": report.summary if report else "Verification started in background.",
                }

            # Synchronous verification (default for API tests & CLI scripts)
            if report:
                report.state_snapshot = prior_state
                db.flush()
            saved_verifications = self._run_and_persist_verification(
                db=db,
                report_id=rec.report_id,
                recommendation_id=rec.id,
                incident_id=rec.incident_id,
                namespace=rec.namespace,
                deployment_name=rem_result["name"],
            )
            db.refresh(report) if report else None
            return {
                "recommendation_id": rec.id,
                "approval_id": approval.id,
                "remediation": rem_result,
                "verification": saved_verifications,
                "verification_state": "completed",
                "report_id": rec.report_id,
                "report_status": report.status if report else "unknown",
                "final_report": report.summary if report else "",
            }
        else:
            # Remediation failed or was denied: allow a retry that requires a NEW explicit approval.
            rec.approval_status = "pending"
            prior_state.update(
                {
                    "namespace": rec.namespace,
                    "approval_status": "awaiting_approval",
                    "approval_decision_by": operator_name,
                    "approval_comment": comment,
                    "remediation_results": accumulated_rems,
                }
            )

        db.flush()
        if report:
            derived_status, derived_summary = self._derive_report_status_and_summary(db, report)
            report.status = derived_status
            report.summary = derived_summary
            prior_state["status"] = derived_status
            prior_state["final_report"] = derived_summary
            report.state_snapshot = prior_state

        db.commit()

        return {
            "recommendation_id": rec.id,
            "approval_id": approval.id,
            "remediation": rem_result,
            "verification": saved_verifications,
            "report_status": report.status if report else "unknown",
            "final_report": report.summary if report else "",
        }

    def _run_and_persist_verification(
        self,
        db: Session,
        report_id: int,
        recommendation_id: int,
        incident_id: Optional[int],
        namespace: str,
        deployment_name: str,
    ) -> List[Dict[str, Any]]:
        """Execute VerificationAgent (up to 180s) and persist results + derived report status."""
        verification_data = self.verification_agent.run(
            namespace=namespace,
            deployment_names=[deployment_name],
        )
        saved_verifications: List[Dict[str, Any]] = []
        for v in verification_data.get("verifications", []):
            v_row = VerificationRecord(
                report_id=report_id,
                namespace=v["namespace"],
                deployment_name=v["deployment_name"],
                deployment_ready=v["deployment_ready"],
                ready_replicas=v["ready_replicas"],
                desired_replicas=v["desired_replicas"],
                pods_status=v["pods_status"],
                restart_counts=v["restart_counts"],
                health_check_status=str(v["health_check_status"])[:255],
                resolved=v["resolved"],
                recovery_report=v["recovery_report"],
            )
            db.add(v_row)
            saved_verifications.append(v)
            if v["resolved"] and incident_id:
                inc = db.query(DetectedIncident).filter(DetectedIncident.id == incident_id).first()
                if inc:
                    inc.status = "resolved"

        db.flush()
        report = db.query(DiagnosticReport).filter(DiagnosticReport.id == report_id).first()
        if report:
            prior_state = dict(report.state_snapshot or {})
            prior_state["verification"] = verification_data
            prior_state["verification_state"] = "completed"
            derived_status, derived_summary = self._derive_report_status_and_summary(db, report)
            report.status = derived_status
            report.summary = derived_summary
            prior_state["status"] = derived_status
            prior_state["final_report"] = derived_summary
            report.state_snapshot = prior_state
        db.commit()
        return saved_verifications

    def reject_recommendation(
        self,
        db: Session,
        recommendation_id: int,
        operator_name: str,
        comment: str = "",
    ) -> Dict[str, Any]:
        """Atomically record human rejection so NO modification is applied to the cluster."""
        rec = db.query(Recommendation).filter(Recommendation.id == recommendation_id).first()
        if not rec:
            raise LookupError(f"Recommendation #{recommendation_id} not found.")
        if rec.approval_status != "pending":
            raise ValueError(f"Recommendation #{recommendation_id} is '{rec.approval_status}' and cannot be rejected.")

        operator = self._get_or_create_operator(db, operator_name)

        claimed = (
            db.query(Recommendation)
            .filter(
                Recommendation.id == recommendation_id,
                Recommendation.approval_status == "pending",
            )
            .update({"approval_status": "rejected"}, synchronize_session="fetch")
        )
        if claimed == 0:
            db.rollback()
            raise ValueError(f"Recommendation #{recommendation_id} is no longer pending and cannot be rejected.")

        approval = ApprovalRecord(
            recommendation_id=rec.id,
            operator_id=operator.id,
            operator_name=str(operator_name)[:120],
            decision="rejected",
            comment=comment,
        )
        db.add(approval)
        db.flush()

        report = db.query(DiagnosticReport).filter(DiagnosticReport.id == rec.report_id).first()
        if report:
            derived_status, derived_summary = self._derive_report_status_and_summary(db, report)
            report.status = derived_status
            report.summary = derived_summary
            snapshot = dict(report.state_snapshot or {})
            snapshot["approval_status"] = derived_status
            snapshot["approval_decision_by"] = operator_name
            snapshot["approval_comment"] = comment
            snapshot["status"] = derived_status
            snapshot["final_report"] = derived_summary
            report.state_snapshot = snapshot

        db.commit()
        db.refresh(approval)

        record_audit_event(
            db,
            actor=operator_name,
            action="recommendation_rejected",
            resource_type=rec.resource_kind,
            resource_name=rec.resource_name,
            namespace=rec.namespace,
            outcome="denied",
            details={"recommendation_id": rec.id, "comment": comment},
        )
        return {
            "recommendation_id": rec.id,
            "approval_id": approval.id,
            "decision": "rejected",
            "operator_name": operator_name,
            "comment": comment,
            "report_status": report.status if report else "unknown",
        }

    def propose_image_override(
        self,
        db: Session,
        report_id: int,
        incident_id: int,
        new_image: str,
        requested_by: str = "platform-operator",
    ) -> Dict[str, Any]:
        """Create a policy-validated Recommendation for an ImagePullBackOff using an operator-supplied image.

        The AI/LLM never guesses a container image. The human operator supplies the exact
        verified image ref; KubeOps builds the patch, validates it via PolicyEngine, and
        places it in Approval Center (or marks it blocked_by_policy if policy rejects it).
        """
        from copy import deepcopy
        from app.services.yaml_utils import clean_k8s_manifest, to_yaml, unified_diff

        report = db.query(DiagnosticReport).filter(DiagnosticReport.id == report_id).first()
        if not report:
            raise LookupError(f"Diagnostic report #{report_id} not found.")

        incident = (
            db.query(DetectedIncident)
            .filter(DetectedIncident.id == incident_id, DetectedIncident.report_id == report_id)
            .first()
        )
        if not incident:
            raise LookupError(f"Incident #{incident_id} not found in report #{report_id}.")

        if incident.failure_type not in ("ImagePullBackOff", "ErrImagePull", "InvalidImageName"):
            raise ValueError(
                f"Image override is only supported for ImagePullBackOff/ErrImagePull/InvalidImageName "
                f"(got '{incident.failure_type}')."
            )

        decision = self.rbac.can_discover(incident.namespace)
        if not decision.allowed:
            raise PermissionError(decision.reason)

        raw_manifest = self.cluster_client.get_deployment_manifest(incident.namespace, incident.deployment_name)
        old_clean = clean_k8s_manifest(raw_manifest)
        proposed = deepcopy(old_clean)

        pod_spec = proposed.setdefault("spec", {}).setdefault("template", {}).setdefault("spec", {})
        containers = pod_spec.get("containers") or []
        target = next((c for c in containers if c.get("name") == incident.container_name), None)
        if target is None and containers and not incident.container_name:
            target = containers[0]
        if target is None:
            raise LookupError(
                f"Container '{incident.container_name}' not found in Deployment "
                f"'{incident.namespace}/{incident.deployment_name}'."
            )

        c_name = target.get("name", "app")
        old_image = str(target.get("image", ""))
        cleaned_image = new_image.strip()
        target["image"] = cleaned_image

        old_yaml = to_yaml(old_clean)
        proposed_yaml = to_yaml(proposed)
        diff_text = unified_diff(old_yaml, proposed_yaml, filename=f"{incident.deployment_name}.yaml")
        patch_json = {
            "spec": {
                "template": {
                    "spec": {
                        "containers": [{"name": c_name, "image": cleaned_image}],
                    }
                }
            }
        }
        changes = [
            {
                "field": f"spec.template.spec.containers[{c_name}].image",
                "before": old_image,
                "after": cleaned_image,
                "reason": (
                    f"Operator-supplied image override proposed by '{requested_by}' "
                    "(AI never guesses replacement images)."
                ),
            }
        ]
        summary = f"Operator image override: replace '{old_image}' with '{cleaned_image}' on '{incident.deployment_name}/{c_name}'."

        policy_result = self.policy_engine.validate_manifest_yaml(
            yaml_text=proposed_yaml,
            target_namespace=incident.namespace,
        )
        violations_list = [v.to_dict() for v in policy_result.violations]
        policy_passed = policy_result.passed
        dry_run_passed = False
        dry_run_message = "skipped (policy blocked)"
        if policy_passed:
            try:
                dry_resp = self.cluster_client.dry_run_patch_deployment(
                    namespace=incident.namespace,
                    name=incident.deployment_name,
                    patch_body=patch_json,
                )
                dry_run_passed = True
                dry_run_message = f"passed ({dry_resp.get('status')}, source={dry_resp.get('data_source')})"
            except Exception as exc:
                dry_run_passed = False
                dry_run_message = f"failed: {exc}"[:255]
                policy_passed = False
                violations_list.append({"rule": "DRY_RUN_FAILED", "severity": "critical", "message": dry_run_message})

        # Supersede any older pending recommendation for this same deployment
        db.query(Recommendation).filter(
            Recommendation.namespace == incident.namespace,
            Recommendation.resource_name == incident.deployment_name,
            Recommendation.approval_status == "pending",
        ).update({"approval_status": "superseded"}, synchronize_session="fetch")

        rec = Recommendation(
            report_id=report.id,
            incident_id=incident.id,
            namespace=incident.namespace,
            resource_kind="Deployment",
            resource_name=incident.deployment_name,
            summary=summary,
            old_yaml=old_yaml,
            proposed_yaml=proposed_yaml,
            diff_text=diff_text,
            patch_json=patch_json,
            changes_explanation=changes,
            capacity_analysis={},
            policy_passed=policy_passed,
            policy_violations=violations_list,
            policy_warnings=policy_result.warnings,
            dry_run_passed=dry_run_passed,
            dry_run_message=dry_run_message,
            approval_status="pending" if policy_passed else "blocked_by_policy",
        )
        db.add(rec)
        db.flush()

        new_status, new_summary = self._derive_report_status_and_summary(db, report)
        report.status = new_status
        report.summary = new_summary
        db.commit()
        db.refresh(rec)

        record_audit_event(
            db,
            actor=requested_by,
            action="image_override_proposed",
            resource_type="Deployment",
            resource_name=incident.deployment_name,
            namespace=incident.namespace,
            outcome="success" if policy_passed else "denied",
            details={
                "report_id": report.id,
                "incident_id": incident.id,
                "recommendation_id": rec.id,
                "old_image": old_image,
                "new_image": cleaned_image,
                "policy_passed": policy_passed,
                "dry_run_passed": dry_run_passed,
                "dry_run_message": dry_run_message,
                "violations": rec.policy_violations,
            },
        )
        return {
            "recommendation_id": rec.id,
            "report_id": report.id,
            "incident_id": incident.id,
            "namespace": rec.namespace,
            "resource_name": rec.resource_name,
            "old_image": old_image,
            "new_image": cleaned_image,
            "policy_passed": rec.policy_passed,
            "policy_violations": rec.policy_violations,
            "policy_warnings": rec.policy_warnings,
            "dry_run_passed": rec.dry_run_passed,
            "dry_run_message": rec.dry_run_message,
            "approval_status": rec.approval_status,
            "diff_text": rec.diff_text,
            "report_status": report.status,
        }

    @staticmethod
    def _derive_report_status_and_summary(db: Session, report: DiagnosticReport) -> tuple[str, str]:
        """Derive overall report status from ALL of its recommendations and latest outcomes."""
        recs = (
            db.query(Recommendation)
            .filter(Recommendation.report_id == report.id)
            .order_by(Recommendation.id.asc())
            .all()
        )
        if not recs:
            return report.status, report.summary

        fresh_pending = 0
        failed_errors: List[str] = []
        succeeded_resolved = 0
        succeeded_incomplete = 0
        rejected = 0
        blocked = 0
        recovery_notes: List[str] = []

        for r in recs:
            latest_rem = (
                db.query(RemediationRecord)
                .filter(RemediationRecord.recommendation_id == r.id)
                .order_by(RemediationRecord.id.desc())
                .first()
            )
            if r.approval_status == "pending":
                if latest_rem and latest_rem.status in ("failed", "denied"):
                    err = latest_rem.error_message or f"Remediation {latest_rem.status} for '{r.resource_name}'."
                    failed_errors.append(f"{r.resource_name}: {err}")
                else:
                    fresh_pending += 1
            elif r.approval_status == "approved":
                if latest_rem and latest_rem.status == "succeeded":
                    latest_ver = (
                        db.query(VerificationRecord)
                        .filter(
                            VerificationRecord.report_id == report.id,
                            VerificationRecord.deployment_name == r.resource_name,
                        )
                        .order_by(VerificationRecord.id.desc())
                        .first()
                    )
                    if latest_ver and latest_ver.resolved:
                        succeeded_resolved += 1
                        recovery_notes.append(latest_ver.recovery_report)
                    else:
                        succeeded_incomplete += 1
                        if latest_ver:
                            recovery_notes.append(latest_ver.recovery_report)
                elif latest_rem and latest_rem.status in ("failed", "denied"):
                    err = latest_rem.error_message or f"Remediation {latest_rem.status} for '{r.resource_name}'."
                    failed_errors.append(f"{r.resource_name}: {err}")
            elif r.approval_status == "rejected":
                rejected += 1
            elif r.approval_status == "blocked_by_policy":
                blocked += 1

        total = len(recs)
        succeeded_total = succeeded_resolved + succeeded_incomplete

        if fresh_pending > 0:
            return (
                "awaiting_approval",
                f"{fresh_pending} of {total} recommendation(s) still awaiting human approval "
                f"({succeeded_resolved} resolved, {rejected} rejected).",
            )
        if failed_errors:
            return (
                "remediation_failed",
                "Remediation failed — retry requires a new human approval. " + " | ".join(failed_errors),
            )
        if succeeded_resolved == total:
            return "resolved", " ".join(recovery_notes) or "All recommendations applied and verified healthy."
        if succeeded_total > 0:
            summary = (
                f"Partially resolved: {succeeded_resolved} resolved, {succeeded_incomplete} incomplete, "
                f"{rejected} rejected, {blocked} policy-blocked."
            )
            if recovery_notes:
                summary += " " + " ".join(recovery_notes)
            return "partially_resolved", summary
        if rejected > 0:
            return "rejected", f"{rejected} recommendation(s) rejected. No cluster changes applied."
        if blocked == total:
            return "policy_blocked", "All recommendations were blocked by security/RBAC policy."
        return report.status, report.summary

    @staticmethod
    def _get_or_create_operator(db: Session, username: str) -> Operator:
        op = db.query(Operator).filter(Operator.username == username).first()
        if not op:
            op = Operator(username=username, display_name=username, role="operator")
            db.add(op)
            db.flush()
        return op
