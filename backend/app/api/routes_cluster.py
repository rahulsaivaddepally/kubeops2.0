"""Read-only Kubernetes cluster discovery endpoints."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.deps import get_orchestrator
from app.database.models import DetectedIncident, DiagnosticReport, Recommendation
from app.database.schemas import RBACCheckRequest
from app.database.session import get_db
from app.kubernetes.cluster_client import reset_mock_cluster
from app.orchestrator.workflow import OperationsWorkflowOrchestrator
from app.security.sanitizer import redact_text
from app.services.audit_service import record_audit_event

router = APIRouter(prefix="/api/cluster", tags=["cluster"])


@router.get("/overview")
def cluster_overview(
    orchestrator: OperationsWorkflowOrchestrator = Depends(get_orchestrator),
    db: Session = Depends(get_db),
):
    client = orchestrator.cluster_client
    api_errors = []
    try:
        namespaces = client.list_namespaces()
    except Exception as exc:
        safe_err = redact_text(str(exc))
        namespaces = []
        api_errors.append(safe_err)

    total_deployments = 0
    total_pods = 0
    running_pods = 0
    failed_pods = 0
    pending_pods = 0
    restarting_pods = 0
    namespace_errors = 0
    namespace_summaries = []

    for ns in namespaces:
        try:
            deps = client.list_deployments(ns)
            pods = client.list_pods(ns)
        except Exception as exc:
            namespace_errors += 1
            safe_err = redact_text(str(exc))
            api_errors.append(f"{ns}: {safe_err}")
            namespace_summaries.append(
                {
                    "namespace": ns,
                    "deployments": 0,
                    "pods": 0,
                    "running_pods": 0,
                    "failed_pods": 0,
                    "can_remediate": orchestrator.rbac.can_remediate(ns).allowed,
                    "error": safe_err,
                }
            )
            continue
        total_deployments += len(deps)
        total_pods += len(pods)
        ns_running = 0
        ns_failed = 0
        for p in pods:
            if p.get("ready") and p.get("phase") == "Running":
                running_pods += 1
                ns_running += 1
            elif p.get("phase") == "Pending":
                pending_pods += 1
                failed_pods += 1
                ns_failed += 1
            else:
                failed_pods += 1
                ns_failed += 1
            if p.get("restarts", 0) > 0:
                restarting_pods += 1
        namespace_summaries.append(
            {
                "namespace": ns,
                "deployments": len(deps),
                "pods": len(pods),
                "running_pods": ns_running,
                "failed_pods": ns_failed,
                "can_remediate": orchestrator.rbac.can_remediate(ns).allowed,
            }
        )

    api_available = len(api_errors) == 0
    if not namespaces and api_errors:
        health = "unknown"
    elif namespace_errors > 0 and namespace_errors >= len(namespaces):
        health = "unknown"
    elif namespace_errors > 0:
        health = "degraded"
    elif failed_pods == 0:
        health = "healthy"
    elif running_pods > 0:
        health = "degraded"
    else:
        health = "critical"

    recent_incidents = (
        db.query(DetectedIncident).order_by(DetectedIncident.detected_at.desc()).limit(6).all()
    )
    pending_approvals = (
        db.query(Recommendation).filter(Recommendation.approval_status == "pending").count()
    )
    total_reports = db.query(DiagnosticReport).count()

    return {
        "cluster_health": health,
        "api_available": api_available,
        "api_errors": api_errors,
        "data_source": client.data_source,
        "is_mock": client.is_mock,
        "totals": {
            "namespaces": len(namespaces),
            "deployments": total_deployments,
            "pods": total_pods,
            "running_pods": running_pods,
            "failed_pods": failed_pods,
            "pending_pods": pending_pods,
            "restarting_pods": restarting_pods,
            "pending_approvals": pending_approvals,
            "diagnostic_reports": total_reports,
        },
        "namespaces": namespace_summaries,
        "recent_incidents": [
            {
                "id": inc.id,
                "report_id": inc.report_id,
                "namespace": inc.namespace,
                "deployment_name": inc.deployment_name,
                "pod_name": inc.pod_name,
                "failure_type": inc.failure_type,
                "severity": inc.severity,
                "status": inc.status,
                "detected_at": inc.detected_at.isoformat(),
            }
            for inc in recent_incidents
        ],
        "prometheus": orchestrator.prometheus.check_health(),
    }


@router.get("/namespaces")
def list_namespaces(orchestrator: OperationsWorkflowOrchestrator = Depends(get_orchestrator)):
    namespaces = orchestrator.cluster_client.list_namespaces()
    return {
        "data_source": orchestrator.cluster_client.data_source,
        "is_mock": orchestrator.cluster_client.is_mock,
        "namespaces": [
            {
                "name": ns,
                "can_discover": orchestrator.rbac.can_discover(ns).allowed,
                "can_remediate": orchestrator.rbac.can_remediate(ns).allowed,
            }
            for ns in namespaces
        ],
    }


@router.get("/deployments")
def list_deployments(
    namespace: str = Query(..., min_length=1, max_length=63),
    orchestrator: OperationsWorkflowOrchestrator = Depends(get_orchestrator),
):
    try:
        items = orchestrator.cluster_client.list_deployments(namespace)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    return {
        "namespace": namespace,
        "data_source": orchestrator.cluster_client.data_source,
        "is_mock": orchestrator.cluster_client.is_mock,
        "deployments": items,
    }


@router.get("/pods")
def list_pods(
    namespace: str = Query(..., min_length=1, max_length=63),
    orchestrator: OperationsWorkflowOrchestrator = Depends(get_orchestrator),
):
    try:
        items = orchestrator.cluster_client.list_pods(namespace)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    return {
        "namespace": namespace,
        "data_source": orchestrator.cluster_client.data_source,
        "is_mock": orchestrator.cluster_client.is_mock,
        "pods": items,
    }


@router.get("/services")
def list_services(
    namespace: str = Query(..., min_length=1, max_length=63),
    orchestrator: OperationsWorkflowOrchestrator = Depends(get_orchestrator),
):
    try:
        items = orchestrator.cluster_client.list_services(namespace)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    return {
        "namespace": namespace,
        "data_source": orchestrator.cluster_client.data_source,
        "services": items,
    }


@router.get("/events")
def list_events(
    namespace: str = Query(..., min_length=1, max_length=63),
    orchestrator: OperationsWorkflowOrchestrator = Depends(get_orchestrator),
):
    try:
        items = orchestrator.cluster_client.list_events(namespace)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    return {
        "namespace": namespace,
        "data_source": orchestrator.cluster_client.data_source,
        "events": items,
    }


@router.get("/pods/{namespace}/{pod_name}/logs")
def get_pod_logs(
    namespace: str,
    pod_name: str,
    container: Optional[str] = Query(default=None),
    tail_lines: int = Query(default=100, ge=1, le=500),
    orchestrator: OperationsWorkflowOrchestrator = Depends(get_orchestrator),
):
    try:
        logs = orchestrator.cluster_client.get_pod_logs(
            namespace=namespace, pod_name=pod_name, container=container, tail_lines=tail_lines
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    return {
        "namespace": namespace,
        "pod_name": pod_name,
        "data_source": orchestrator.cluster_client.data_source,
        "logs": logs,
    }


@router.get("/metrics")
def get_metrics(
    namespace: str = Query(..., min_length=1, max_length=63),
    orchestrator: OperationsWorkflowOrchestrator = Depends(get_orchestrator),
):
    prom = orchestrator.prometheus.get_namespace_pod_metrics(namespace)
    if prom["available"]:
        return prom
    return orchestrator.cluster_client.get_metrics_server_pods(namespace)


@router.post("/rbac-check")
def rbac_check(
    payload: RBACCheckRequest,
    orchestrator: OperationsWorkflowOrchestrator = Depends(get_orchestrator),
    db: Session = Depends(get_db),
):
    decision = orchestrator.rbac.check_access(
        namespace=payload.namespace,
        resource_kind=payload.resource_kind,
        verb=payload.verb,
    )
    record_audit_event(
        db=db,
        actor="rbac-tester",
        action=f"rbac_check:{payload.verb}",
        resource_type=payload.resource_kind,
        resource_name="*",
        namespace=payload.namespace,
        outcome="allowed" if decision.allowed else "denied",
        details={"reason": decision.reason},
    )
    return {
        "allowed": decision.allowed,
        "namespace": decision.namespace,
        "resource_kind": decision.resource_kind,
        "verb": decision.verb,
        "reason": decision.reason,
    }


@router.post("/mock/reset")
def reset_mock_demo(
    orchestrator: OperationsWorkflowOrchestrator = Depends(get_orchestrator),
):
    """Reset the simulated mock cluster back to its 4 demo failure scenarios."""
    if not orchestrator.cluster_client.is_mock:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Reset is only available when K8S_MODE=mock.",
        )
    reset_mock_cluster()
    return {"status": "reset", "message": "Mock cluster reset to all 4 failure scenarios in dev-team."}
