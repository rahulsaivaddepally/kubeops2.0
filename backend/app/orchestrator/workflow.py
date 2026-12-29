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
        self.manifest_agent = ManifestAgent()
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

        final_state = self.analysis_graph.invoke(initial_state)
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
                policy_passed=bool(prop.get("policy_passed", False)),
                policy_violations=prop.get("policy_violations", []),
                policy_warnings=prop.get("policy_warnings", []),
                approval_status="pending" if prop.get("policy_passed") else "blocked_by_policy",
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
            # Verify only the newly remediated target
            verification_data = self.verification_agent.run(
                namespace=rec.namespace,
                deployment_names=[rem_result["name"]],
            )
            prior_state["verification"] = verification_data

            for v in verification_data.get("verifications", []):
                v_row = VerificationRecord(
                    report_id=rec.report_id,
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

                if v["resolved"] and rec.incident_id:
                    inc = db.query(DetectedIncident).filter(DetectedIncident.id == rec.incident_id).first()
                    if inc:
                        inc.status = "resolved"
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
