"""LangGraph diagnostic workflow endpoints."""

from typing import List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session, joinedload

from app.api.deps import get_orchestrator
from app.database.models import DiagnosticReport, Recommendation
from app.database.schemas import (
    DiagnoseRequest,
    DiagnosticReportDetailOut,
    DiagnosticReportSummaryOut,
)
from app.database.session import get_db
from app.orchestrator.workflow import OperationsWorkflowOrchestrator

router = APIRouter(prefix="/api/workflows", tags=["workflows"])


@router.post("/diagnose", response_model=DiagnosticReportDetailOut, status_code=status.HTTP_201_CREATED)
def run_diagnosis_workflow(
    payload: DiagnoseRequest,
    orchestrator: OperationsWorkflowOrchestrator = Depends(get_orchestrator),
    db: Session = Depends(get_db),
):
    """Trigger Agents 1-5 via LangGraph and pause at Human Approval."""
    try:
        report = orchestrator.run_diagnosis(
            db=db,
            namespace=payload.namespace,
            target_deployment=payload.target_deployment,
            requested_by=payload.requested_by,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Workflow failed: {exc}")

    return _load_report_detail(db, report.id)


@router.get("", response_model=List[DiagnosticReportSummaryOut])
def list_workflows(limit: int = 50, db: Session = Depends(get_db)):
    return (
        db.query(DiagnosticReport)
        .order_by(DiagnosticReport.created_at.desc())
        .limit(min(max(limit, 1), 200))
        .all()
    )


@router.get("/{report_id}", response_model=DiagnosticReportDetailOut)
def get_workflow_detail(report_id: int, db: Session = Depends(get_db)):
    return _load_report_detail(db, report_id)


@router.get("/{report_id}/yaml")
def get_workflow_yaml_recommendations(report_id: int, db: Session = Depends(get_db)):
    report = db.query(DiagnosticReport).filter(DiagnosticReport.id == report_id).first()
    if not report:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Report #{report_id} not found.")
    recs = db.query(Recommendation).filter(Recommendation.report_id == report_id).all()
    return {
        "report_id": report_id,
        "namespace": report.namespace,
        "recommendations": [
            {
                "id": r.id,
                "resource_name": r.resource_name,
                "summary": r.summary,
                "old_yaml": r.old_yaml,
                "proposed_yaml": r.proposed_yaml,
                "diff_text": r.diff_text,
                "changes_explanation": r.changes_explanation,
                "policy_passed": r.policy_passed,
                "policy_violations": r.policy_violations,
                "policy_warnings": r.policy_warnings,
                "approval_status": r.approval_status,
            }
            for r in recs
        ],
    }


def _load_report_detail(db: Session, report_id: int) -> DiagnosticReport:
    report = (
        db.query(DiagnosticReport)
        .options(
            joinedload(DiagnosticReport.incidents),
            joinedload(DiagnosticReport.recommendations).joinedload(Recommendation.approvals),
            joinedload(DiagnosticReport.remediations),
            joinedload(DiagnosticReport.verifications),
        )
        .filter(DiagnosticReport.id == report_id)
        .first()
    )
    if not report:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Report #{report_id} not found.")
    return report
