"""SQLAlchemy 2.0 ORM models for diagnostic history, approvals, and auditing."""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.session import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Operator(Base):
    """Represents a human operator interacting with the platform."""

    __tablename__ = "operators"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(120), unique=True, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    role: Mapped[str] = mapped_column(String(60), default="operator", nullable=False)
    email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    approvals: Mapped[List["ApprovalRecord"]] = relationship(back_populates="operator")


class DiagnosticReport(Base):
    """Tracks one complete LangGraph orchestration run."""

    __tablename__ = "diagnostic_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    thread_id: Mapped[str] = mapped_column(String(120), unique=True, nullable=False, index=True)
    namespace: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    target_deployment: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    requested_by: Mapped[str] = mapped_column(String(120), default="platform-operator", nullable=False)
    status: Mapped[str] = mapped_column(String(50), default="running", nullable=False, index=True)
    data_source: Mapped[str] = mapped_column(String(30), default="mock", nullable=False)
    ai_provider: Mapped[str] = mapped_column(String(30), default="mock", nullable=False)
    summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    prometheus_available: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    state_snapshot: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    incidents: Mapped[List["DetectedIncident"]] = relationship(
        back_populates="report", cascade="all, delete-orphan"
    )
    recommendations: Mapped[List["Recommendation"]] = relationship(
        back_populates="report", cascade="all, delete-orphan"
    )
    remediations: Mapped[List["RemediationRecord"]] = relationship(
        back_populates="report", cascade="all, delete-orphan"
    )
    verifications: Mapped[List["VerificationRecord"]] = relationship(
        back_populates="report", cascade="all, delete-orphan"
    )


class DetectedIncident(Base):
    """A single Kubernetes failure identified by the Diagnostics Agent."""

    __tablename__ = "detected_incidents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    report_id: Mapped[int] = mapped_column(ForeignKey("diagnostic_reports.id", ondelete="CASCADE"), index=True)
    namespace: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    deployment_name: Mapped[str] = mapped_column(String(200), nullable=False)
    pod_name: Mapped[str] = mapped_column(String(253), nullable=False)
    container_name: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    failure_type: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    severity: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    root_cause: Mapped[str] = mapped_column(Text, nullable=False)
    ai_explanation: Mapped[str] = mapped_column(Text, default="", nullable=False)
    evidence: Mapped[List[Dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(40), default="open", nullable=False)
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    report: Mapped["DiagnosticReport"] = relationship(back_populates="incidents")
    recommendations: Mapped[List["Recommendation"]] = relationship(back_populates="incident")


class Recommendation(Base):
    """Manifest, capacity, and policy output proposing a safe remediation."""

    __tablename__ = "recommendations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    report_id: Mapped[int] = mapped_column(ForeignKey("diagnostic_reports.id", ondelete="CASCADE"), index=True)
    incident_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("detected_incidents.id", ondelete="SET NULL"), nullable=True, index=True
    )
    namespace: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    resource_kind: Mapped[str] = mapped_column(String(60), default="Deployment", nullable=False)
    resource_name: Mapped[str] = mapped_column(String(200), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    old_yaml: Mapped[str] = mapped_column(Text, nullable=False)
    proposed_yaml: Mapped[str] = mapped_column(Text, nullable=False)
    diff_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    patch_json: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    changes_explanation: Mapped[List[Dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    capacity_analysis: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    policy_passed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    policy_violations: Mapped[List[Dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    policy_warnings: Mapped[List[str]] = mapped_column(JSON, default=list, nullable=False)
    dry_run_passed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    dry_run_message: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    approval_status: Mapped[str] = mapped_column(String(40), default="pending", nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    report: Mapped["DiagnosticReport"] = relationship(back_populates="recommendations")
    incident: Mapped[Optional["DetectedIncident"]] = relationship(back_populates="recommendations")
    approvals: Mapped[List["ApprovalRecord"]] = relationship(
        back_populates="recommendation", cascade="all, delete-orphan"
    )
    remediations: Mapped[List["RemediationRecord"]] = relationship(back_populates="recommendation")


class ApprovalRecord(Base):
    """Stores explicit human approval or rejection before any cluster write."""

    __tablename__ = "approval_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    recommendation_id: Mapped[int] = mapped_column(
        ForeignKey("recommendations.id", ondelete="CASCADE"), index=True
    )
    operator_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("operators.id", ondelete="SET NULL"), nullable=True
    )
    operator_name: Mapped[str] = mapped_column(String(120), nullable=False)
    decision: Mapped[str] = mapped_column(String(30), nullable=False, index=True)  # approved | rejected
    comment: Mapped[str] = mapped_column(Text, default="", nullable=False)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    recommendation: Mapped["Recommendation"] = relationship(back_populates="approvals")
    operator: Mapped[Optional["Operator"]] = relationship(back_populates="approvals")


class RemediationRecord(Base):
    """Audit record of an executed controlled remediation."""

    __tablename__ = "remediation_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    report_id: Mapped[int] = mapped_column(ForeignKey("diagnostic_reports.id", ondelete="CASCADE"), index=True)
    recommendation_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("recommendations.id", ondelete="SET NULL"), nullable=True
    )
    target_namespace: Mapped[str] = mapped_column(String(120), nullable=False)
    target_kind: Mapped[str] = mapped_column(String(60), default="Deployment", nullable=False)
    target_name: Mapped[str] = mapped_column(String(200), nullable=False)
    action: Mapped[str] = mapped_column(String(80), default="patch_deployment", nullable=False)
    status: Mapped[str] = mapped_column(String(40), nullable=False, index=True)  # succeeded | failed | denied
    applied_patch: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    revision_before: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    revision_after: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    diff_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    dry_run_result: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    response_summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    error_message: Mapped[str] = mapped_column(Text, default="", nullable=False)
    executed_by: Mapped[str] = mapped_column(String(255), default="remediation-executor", nullable=False)
    executed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    report: Mapped["DiagnosticReport"] = relationship(back_populates="remediations")
    recommendation: Mapped[Optional["Recommendation"]] = relationship(back_populates="remediations")


class VerificationRecord(Base):
    """Post-remediation verification generated by the Verification Agent."""

    __tablename__ = "verification_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    report_id: Mapped[int] = mapped_column(ForeignKey("diagnostic_reports.id", ondelete="CASCADE"), index=True)
    namespace: Mapped[str] = mapped_column(String(120), nullable=False)
    deployment_name: Mapped[str] = mapped_column(String(200), nullable=False)
    deployment_ready: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    ready_replicas: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    desired_replicas: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    pods_status: Mapped[List[Dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    restart_counts: Mapped[Dict[str, int]] = mapped_column(JSON, default=dict, nullable=False)
    health_check_status: Mapped[str] = mapped_column(String(255), default="not_checked", nullable=False)
    resolved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    recovery_report: Mapped[str] = mapped_column(Text, default="", nullable=False)
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    report: Mapped["DiagnosticReport"] = relationship(back_populates="verifications")


class AuditLog(Base):
    """Immutable-style security audit log (never stores Kubernetes Secrets)."""

    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    resource_type: Mapped[str] = mapped_column(String(80), nullable=False)
    resource_name: Mapped[str] = mapped_column(String(253), nullable=False)
    namespace: Mapped[str] = mapped_column(String(120), default="", nullable=False, index=True)
    outcome: Mapped[str] = mapped_column(String(40), nullable=False, index=True)  # allowed | denied | success | error
    details: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
