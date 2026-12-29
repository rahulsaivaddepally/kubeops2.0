"""Isolated, least-privilege remediation execution component.

This module is the ONLY component allowed to call `patch_deployment`.
Before touching the cluster it re-checks ALL safety gates server-side:
  1. Explicit human approval exists in the database for the recommendation.
  2. Namespace & resource kind pass RBACGuard (e.g., `dev-team` allowed, `test-team` denied).
  3. `patch_json` is non-empty and the live Deployment has NOT changed since diagnosis.
  4. Applying `patch_json` onto the live Deployment in memory passes PolicyEngine
     (preventing any mismatch or tampering between `proposed_yaml` and `patch_json`).
  5. Only structured JSON patches on `Deployment` are permitted (never shell commands).
"""

import logging
from typing import Any, Dict

import yaml
from sqlalchemy.orm import Session

from app.database.models import ApprovalRecord, Recommendation, RemediationRecord
from app.kubernetes.cluster_client import KubernetesClusterClient, apply_strategic_patch
from app.security.policy_engine import PolicyEngine
from app.security.rbac import RBACGuard
from app.services.audit_service import record_audit_event
from app.services.yaml_utils import clean_k8s_manifest

logger = logging.getLogger(__name__)


class RemediationExecutor:
    """Safely applies an approved, policy-validated Deployment patch."""

    def __init__(
        self,
        cluster_client: KubernetesClusterClient | None = None,
        rbac: RBACGuard | None = None,
        policy: PolicyEngine | None = None,
    ):
        self.rbac = rbac or RBACGuard()
        self.policy = policy or PolicyEngine(rbac=self.rbac)
        self.client = cluster_client or KubernetesClusterClient(rbac=self.rbac)

    def execute_approved_recommendation(
        self,
        db: Session,
        recommendation: Recommendation,
        actor: str = "remediation-executor",
    ) -> Dict[str, Any]:
        ns = recommendation.namespace
        kind = recommendation.resource_kind
        name = recommendation.resource_name

        # Gate 1: Verify explicit human approval exists in the database
        approval = (
            db.query(ApprovalRecord)
            .filter(
                ApprovalRecord.recommendation_id == recommendation.id,
                ApprovalRecord.decision == "approved",
            )
            .order_by(ApprovalRecord.decided_at.desc())
            .first()
        )
        if not approval:
            msg = f"Remediation refused: no explicit human approval record found for recommendation #{recommendation.id}."
            record_audit_event(db, actor, "remediation_blocked", kind, name, ns, "denied", {"reason": msg})
            return self._record_result(db, recommendation, "denied", "", msg, actor)

        # Gate 2: Re-verify RBAC namespace and kind boundary server-side
        rbac_decision = self.rbac.can_remediate(namespace=ns, resource_kind=kind, verb="patch")
        if not rbac_decision.allowed:
            record_audit_event(
                db, actor, "remediation_rbac_denied", kind, name, ns, "denied", {"reason": rbac_decision.reason}
            )
            return self._record_result(db, recommendation, "denied", "", rbac_decision.reason, actor)

        # Gate 3: Refuse empty patch_json or invalid proposed_yaml
        patch_json = recommendation.patch_json or {}
        if not isinstance(patch_json, dict) or not patch_json:
            msg = "Remediation refused: patch_json is empty; nothing to apply."
            record_audit_event(db, actor, "remediation_empty_patch", kind, name, ns, "denied", {"reason": msg})
            return self._record_result(db, recommendation, "denied", "", msg, actor)

        proposed_result = self.policy.validate_manifest_yaml(recommendation.proposed_yaml, target_namespace=ns)
        if not proposed_result.passed:
            msg = "Remediation refused: proposed manifest failed server-side policy re-validation."
            record_audit_event(
                db,
                actor,
                "remediation_policy_denied",
                kind,
                name,
                ns,
                "denied",
                {"violations": [v.to_dict() for v in proposed_result.violations]},
            )
            return self._record_result(db, recommendation, "denied", "", msg, actor)

        # Gate 4: Re-read live Deployment, detect drift since diagnosis, merge patch_json
        # in memory, and validate the EXACT resulting manifest before patching.
        try:
            live_raw = self.client.get_deployment_manifest(ns, name)
        except Exception as exc:
            err = f"Remediation failed: unable to re-read live Deployment '{ns}/{name}': {exc}"
            record_audit_event(db, actor, "remediation_read_failed", kind, name, ns, "error", {"error": str(exc)})
            return self._record_result(db, recommendation, "failed", "", err, actor)

        live_clean = clean_k8s_manifest(live_raw)
        try:
            diagnosed_old = yaml.safe_load(recommendation.old_yaml)
        except yaml.YAMLError:
            diagnosed_old = None

        if isinstance(diagnosed_old, dict):
            old_clean = clean_k8s_manifest(diagnosed_old)
            if live_clean != old_clean:
                msg = (
                    f"Remediation refused: Deployment '{ns}/{name}' changed since diagnosis. "
                    f"Re-run diagnosis to generate a fresh proposal before applying."
                )
                record_audit_event(db, actor, "remediation_drift_detected", kind, name, ns, "denied", {"reason": msg})
                return self._record_result(db, recommendation, "denied", "", msg, actor)

        merged_manifest = apply_strategic_patch(live_clean, patch_json)
        merged_policy = self.policy.validate_manifest_dict(merged_manifest, target_namespace=ns)
        if not merged_policy.passed:
            msg = (
                "Remediation refused: applying patch_json to the live Deployment failed "
                "server-side policy validation."
            )
            record_audit_event(
                db,
                actor,
                "remediation_patch_policy_denied",
                kind,
                name,
                ns,
                "denied",
                {"violations": [v.to_dict() for v in merged_policy.violations]},
            )
            return self._record_result(db, recommendation, "denied", "", msg, actor)

        # Gate 5: Server-side dry run (`dry_run="All"`) immediately before applying
        revision_before = str(
            ((live_raw.get("metadata") or {}).get("annotations") or {}).get(
                "deployment.kubernetes.io/revision", ""
            )
        )
        try:
            dry_resp = self.client.dry_run_patch_deployment(
                namespace=ns, name=name, patch_body=patch_json
            )
            dry_run_result = f"passed ({dry_resp.get('status')}, source={dry_resp.get('data_source')})"
        except Exception as exc:
            err = f"Remediation refused: server-side dry run failed for '{ns}/{name}': {exc}"
            record_audit_event(db, actor, "remediation_dry_run_failed", kind, name, ns, "denied", {"error": str(exc)})
            return self._record_result(
                db,
                recommendation,
                "failed",
                "",
                err,
                actor,
                revision_before=revision_before,
                dry_run_result=f"failed: {exc}"[:255],
            )

        # Gate 6: Apply strictly scoped patch through Kubernetes client (never shell)
        try:
            logger.info("Applying approved patch to %s/%s (%s) approved by %s", ns, name, kind, approval.operator_name)
            result = self.client.patch_deployment(namespace=ns, name=name, patch_body=patch_json)
            revision_after = str(result.get("revision") or "")
            summary = (
                f"Applied approved patch to {kind} '{ns}/{name}' "
                f"(rev {revision_before or '?'} -> {revision_after or '?'}, "
                f"approved by '{approval.operator_name}', source={result.get('data_source')})."
            )
            record_audit_event(
                db,
                actor,
                "remediation_applied",
                kind,
                name,
                ns,
                "success",
                {
                    "recommendation_id": recommendation.id,
                    "approved_by": approval.operator_name,
                    "revision_before": revision_before,
                    "revision_after": revision_after,
                    "dry_run_result": dry_run_result,
                },
            )
            return self._record_result(
                db,
                recommendation,
                "succeeded",
                summary,
                "",
                actor,
                revision_before=revision_before,
                revision_after=revision_after,
                dry_run_result=dry_run_result,
            )
        except Exception as exc:
            err = f"Failed to patch {kind} '{ns}/{name}': {exc}"
            logger.exception(err)
            record_audit_event(db, actor, "remediation_failed", kind, name, ns, "error", {"error": str(exc)})
            return self._record_result(
                db,
                recommendation,
                "failed",
                "",
                err,
                actor,
                revision_before=revision_before,
                dry_run_result=dry_run_result,
            )

    @staticmethod
    def _record_result(
        db: Session,
        recommendation: Recommendation,
        status: str,
        summary: str,
        error: str,
        actor: str,
        revision_before: str = "",
        revision_after: str = "",
        dry_run_result: str = "",
    ) -> Dict[str, Any]:
        rec = RemediationRecord(
            report_id=recommendation.report_id,
            recommendation_id=recommendation.id,
            target_namespace=recommendation.namespace,
            target_kind=recommendation.resource_kind,
            target_name=recommendation.resource_name,
            action="patch_deployment",
            status=status,
            applied_patch=recommendation.patch_json if status == "succeeded" else {},
            revision_before=str(revision_before)[:40],
            revision_after=str(revision_after)[:40],
            diff_text=recommendation.diff_text or "",
            dry_run_result=str(dry_run_result)[:255],
            response_summary=summary,
            error_message=error,
            executed_by=str(actor)[:255],
        )
        db.add(rec)
        db.commit()
        db.refresh(rec)
        return {
            "id": rec.id,
            "recommendation_id": recommendation.id,
            "namespace": rec.target_namespace,
            "name": rec.target_name,
            "kind": rec.target_kind,
            "status": status,
            "revision_before": rec.revision_before,
            "revision_after": rec.revision_after,
            "dry_run_result": rec.dry_run_result,
            "summary": summary,
            "error": error,
        }
