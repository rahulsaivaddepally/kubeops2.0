"""End-to-end tests for the LangGraph multi-agent orchestration workflow."""

from app.database.models import DetectedIncident, Recommendation, RemediationRecord, VerificationRecord
from app.orchestrator.workflow import OperationsWorkflowOrchestrator


def test_full_workflow_pause_approve_remediate_and_verify(test_settings, mock_client, db_session):
    orchestrator = OperationsWorkflowOrchestrator(settings=test_settings, cluster_client=mock_client)

    # Step 1: Run diagnosis on imagepull-demo — MUST pause at human approval
    report = orchestrator.run_diagnosis(
        db=db_session,
        namespace="dev-team",
        target_deployment="imagepull-demo",
        requested_by="sre-alice",
    )
    assert report.status == "awaiting_approval"
    assert report.state_snapshot.get("approval_status") == "awaiting_approval"

    incidents = db_session.query(DetectedIncident).filter_by(report_id=report.id).all()
    assert len(incidents) == 1
    assert incidents[0].failure_type == "ImagePullBackOff"

    recs = db_session.query(Recommendation).filter_by(report_id=report.id).all()
    assert len(recs) == 1
    assert recs[0].policy_passed is True
    assert recs[0].approval_status == "pending"
    assert "nginxinc/nginx-unprivileged:1.27-alpine" in recs[0].proposed_yaml

    # Step 2: Explicit human approval resumes remediation & verification
    outcome = orchestrator.approve_and_resume(
        db=db_session,
        recommendation_id=recs[0].id,
        operator_name="sre-alice",
        comment="Approved pinned nginx image tag.",
    )
    assert outcome["remediation"]["status"] == "succeeded"
    assert outcome["report_status"] == "resolved"
    assert len(outcome["verification"]) == 1
    assert outcome["verification"][0]["resolved"] is True

    assert db_session.query(RemediationRecord).filter_by(report_id=report.id).count() == 1
    assert db_session.query(VerificationRecord).filter_by(report_id=report.id).count() == 1


def test_workflow_rejection_applies_no_changes(test_settings, mock_client, db_session):
    orchestrator = OperationsWorkflowOrchestrator(settings=test_settings, cluster_client=mock_client)

    report = orchestrator.run_diagnosis(
        db=db_session,
        namespace="dev-team",
        target_deployment="crashloop-demo",
        requested_by="sre-bob",
    )
    rec = db_session.query(Recommendation).filter_by(report_id=report.id).first()
    res = orchestrator.reject_recommendation(
        db=db_session,
        recommendation_id=rec.id,
        operator_name="sre-bob",
        comment="Hold off until maintenance window.",
    )
    assert res["decision"] == "rejected"
    assert db_session.query(RemediationRecord).filter_by(report_id=report.id).count() == 0

    db_session.refresh(report)
    assert report.status == "rejected"
