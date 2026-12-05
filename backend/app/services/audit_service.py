from typing import Any
from uuid import UUID

from pymongo.database import Database

from app.db.base import insert_doc
from app.models.collaboration import AuditLog


def log_audit(
    db: Database,
    action: str,
    entity_type: str,
    entity_id: UUID,
    actor_id: UUID | None = None,
    decision_id: UUID | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
    extra: dict[str, Any] | None = None,
) -> AuditLog:
    """Record an immutable audit log entry in MongoDB."""
    log_entry = AuditLog(
        actor_id=actor_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        decision_id=decision_id,
        ip_address=ip_address,
        user_agent=user_agent,
        extra=extra or {},
    )
    return insert_doc(db, "audit_logs", log_entry)
