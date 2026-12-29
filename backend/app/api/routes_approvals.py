"""Human-in-the-loop approval and controlled remediation endpoints."""

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session, joinedload

from app.api.deps import get_orchestrator, verify_operator_token
from app.database.models import ApprovalRecord, Recommendation
from app.database.schemas import ApprovalDecisionRequest, ImageOverrideRequest
from app.database.session import get_db
from app.orchestrator.workflow import OperationsWorkflowOrchestrator

router = APIRouter(prefix="/api/approvals", tags=["approvals"])


@router.get("")
def list_approvals(db: Session = Depends(get_db)):
    pending = (
        db.query(Recommendation)
        .options(joinedload(Recommendation.approvals))
        .filter(Recommendation.approval_status == "pending")
        .order_by(Recommendation.created_at.desc())
        .all()
    )
    history = (
        db.query(ApprovalRecord)
        .options(joinedload(ApprovalRecord.recommendation))
        .order_by(ApprovalRecord.decided_at.desc())
        .limit(100)
        .all()
    )
    return {
        "pending": [
            {
                "id": r.id,
                "report_id": r.report_id,
                "namespace": r.namespace,
                "resource_kind": r.resource_kind,
                "resource_name": r.resource_name,
                "summary": r.summary,
                "policy_passed": r.policy_passed,
                "policy_warnings": r.policy_warnings,
                "approval_status": r.approval_status,
                "changes_explanation": r.changes_explanation,
                "diff_text": r.diff_text,
                "created_at": r.created_at.isoformat(),
            }
            for r in pending
        ],
        "history": [
            {
                "id": a.id,
                "recommendation_id": a.recommendation_id,
                "resource_name": a.recommendation.resource_name if a.recommendation else "",
                "namespace": a.recommendation.namespace if a.recommendation else "",
                "operator_name": a.operator_name,
                "decision": a.decision,
                "comment": a.comment,
                "decided_at": a.decided_at.isoformat(),
            }
            for a in history
        ],
    }


@router.post("/image-override", dependencies=[Depends(verify_operator_token)], status_code=status.HTTP_201_CREATED)
def propose_image_override(
    payload: ImageOverrideRequest,
    orchestrator: OperationsWorkflowOrchestrator = Depends(get_orchestrator),
    db: Session = Depends(get_db),
):
    """Create a policy-validated approval request for an operator-supplied image fix."""
    try:
        return orchestrator.propose_image_override(
            db=db,
            report_id=payload.report_id,
            incident_id=payload.incident_id,
            new_image=payload.new_image,
            requested_by=payload.requested_by,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post("/{recommendation_id}/approve", dependencies=[Depends(verify_operator_token)])
def approve_recommendation(
    recommendation_id: int,
    payload: ApprovalDecisionRequest,
    async_verify: bool = Query(default=False, description="Run 180s verification polling in the background"),
    orchestrator: OperationsWorkflowOrchestrator = Depends(get_orchestrator),
    db: Session = Depends(get_db),
):
    try:
        return orchestrator.approve_and_resume(
            db=db,
            recommendation_id=recommendation_id,
            operator_name=payload.operator_name,
            comment=payload.comment,
            async_verify=async_verify,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))


@router.post("/{recommendation_id}/reject", dependencies=[Depends(verify_operator_token)])
def reject_recommendation(
    recommendation_id: int,
    payload: ApprovalDecisionRequest,
    orchestrator: OperationsWorkflowOrchestrator = Depends(get_orchestrator),
    db: Session = Depends(get_db),
):
    try:
        return orchestrator.reject_recommendation(
            db=db,
            recommendation_id=recommendation_id,
            operator_name=payload.operator_name,
            comment=payload.comment,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
