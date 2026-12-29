"""Pydantic v2 request and response schemas for the REST API."""

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field


class DiagnoseRequest(BaseModel):
    namespace: str = Field(..., min_length=1, max_length=63, pattern=r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")
    target_deployment: Optional[str] = Field(
        default=None, max_length=253, pattern=r"^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$"
    )
    requested_by: str = Field(default="platform-operator", min_length=1, max_length=120)


class ApprovalDecisionRequest(BaseModel):
    operator_name: str = Field(default="platform-operator", min_length=1, max_length=120)
    comment: str = Field(default="", max_length=1000)


class ImageOverrideRequest(BaseModel):
    report_id: int = Field(..., ge=1)
    incident_id: int = Field(..., ge=1)
    new_image: str = Field(
        ...,
        min_length=2,
        max_length=255,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._/:@-]*$",
    )
    requested_by: str = Field(default="platform-operator", min_length=1, max_length=120)


class IncidentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    report_id: int
    namespace: str
    deployment_name: str
    pod_name: str
    container_name: str
    failure_type: str
    severity: str
    root_cause: str
    ai_explanation: str
    evidence: List[Dict[str, Any]]
    status: str
    detected_at: datetime


class ApprovalRecordOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    recommendation_id: int
    operator_name: str
    decision: str
    comment: str
    decided_at: datetime


class RecommendationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    report_id: int
    incident_id: Optional[int]
    namespace: str
    resource_kind: str
    resource_name: str
    summary: str
    old_yaml: str
    proposed_yaml: str
    diff_text: str
    patch_json: Dict[str, Any]
    changes_explanation: List[Dict[str, Any]]
    capacity_analysis: Dict[str, Any]
    policy_passed: bool
    policy_violations: List[Dict[str, Any]]
    policy_warnings: List[str]
    dry_run_passed: bool = False
    dry_run_message: str = ""
    approval_status: str
    created_at: datetime
    approvals: List[ApprovalRecordOut] = Field(default_factory=list)


class RemediationRecordOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    report_id: int
    recommendation_id: Optional[int]
    target_namespace: str
    target_kind: str
    target_name: str
    action: str
    status: str
    applied_patch: Dict[str, Any]
    revision_before: str = ""
    revision_after: str = ""
    diff_text: str = ""
    dry_run_result: str = ""
    response_summary: str
    error_message: str
    executed_by: str
    executed_at: datetime


class VerificationRecordOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    report_id: int
    namespace: str
    deployment_name: str
    deployment_ready: bool
    ready_replicas: int
    desired_replicas: int
    pods_status: List[Dict[str, Any]]
    restart_counts: Dict[str, int]
    health_check_status: str
    resolved: bool
    recovery_report: str
    verified_at: datetime


class DiagnosticReportSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    thread_id: str
    namespace: str
    target_deployment: Optional[str]
    requested_by: str
    status: str
    data_source: str
    ai_provider: str
    summary: str
    prometheus_available: bool
    created_at: datetime
    updated_at: datetime


class DiagnosticReportDetailOut(DiagnosticReportSummaryOut):
    incidents: List[IncidentOut] = Field(default_factory=list)
    recommendations: List[RecommendationOut] = Field(default_factory=list)
    remediations: List[RemediationRecordOut] = Field(default_factory=list)
    verifications: List[VerificationRecordOut] = Field(default_factory=list)
    state_snapshot: Dict[str, Any] = Field(default_factory=dict)


class AuditLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    actor: str
    action: str
    resource_type: str
    resource_name: str
    namespace: str
    outcome: str
    details: Dict[str, Any]
    created_at: datetime


class RBACCheckRequest(BaseModel):
    namespace: str = Field(..., min_length=1, max_length=63, pattern=r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")
    resource_kind: str = Field(default="Deployment", min_length=1, max_length=60)
    verb: str = Field(default="patch", pattern=r"^(get|list|watch|patch|update|delete|create)$")
