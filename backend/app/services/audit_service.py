"""Helper for writing sanitized audit log entries to the database."""

from typing import Any, Dict

from sqlalchemy.orm import Session

from app.database.models import AuditLog
from app.security.sanitizer import sanitize_value


def record_audit_event(
    db: Session,
    actor: str,
    action: str,
    resource_type: str,
    resource_name: str,
    namespace: str = "",
    outcome: str = "success",
    details: Dict[str, Any] | None = None,
) -> AuditLog:
    """Persist a sanitized audit log entry (never stores raw secrets)."""
    entry = AuditLog(
        actor=str(actor)[:255],
        action=action,
        resource_type=resource_type,
        resource_name=resource_name,
        namespace=namespace,
        outcome=outcome,
        details=sanitize_value(details or {}),
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return entry
