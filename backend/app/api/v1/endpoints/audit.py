from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pymongo import DESCENDING
from pymongo.database import Database

from app.api.deps import get_db, require_role
from app.db.base import ensure_utc, find_many_docs, find_one_doc
from app.models.collaboration import AuditLog
from app.models.identity import User, UserProfile
from app.schemas.audit import AuditLogOut

router = APIRouter(prefix="/audit", tags=["audit & compliance"])


@router.get("", response_model=list[AuditLogOut])
def list_audit_logs(
    actor_id: UUID | None = None,
    action: str | None = None,
    entity_type: str | None = None,
    decision_id: UUID | None = None,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: User = Depends(require_role("administrator")),
    db: Database = Depends(get_db),
) -> list[AuditLogOut]:
    """Retrieve immutable audit logs (Administrator only)."""
    query: dict[str, Any] = {}

    if actor_id:
        query["actor_id"] = actor_id
    if action:
        query["action"] = action
    if entity_type:
        query["entity_type"] = entity_type
    if decision_id:
        query["decision_id"] = decision_id
    if start_date or end_date:
        date_filter: dict[str, Any] = {}
        if start_date:
            date_filter["$gte"] = ensure_utc(start_date)
        if end_date:
            date_filter["$lte"] = ensure_utc(end_date)
        query["created_at"] = date_filter

    logs = find_many_docs(
        db,
        "audit_logs",
        AuditLog,
        query,
        sort=[("created_at", DESCENDING)],
        skip=skip,
        limit=limit,
    )
    results = []
    for l in logs:
        actor = find_one_doc(db, "users", User, {"_id": str(l.actor_id)}) if l.actor_id else None
        prof = find_one_doc(db, "user_profiles", UserProfile, {"user_id": l.actor_id}) if l.actor_id else None
        a_name = prof.full_name if prof else (actor.email if actor else None)

        results.append(
            AuditLogOut(
                id=l.id,
                actor_id=l.actor_id,
                actor_name=a_name,
                actor_email=actor.email if actor else None,
                action=l.action,
                entity_type=l.entity_type,
                entity_id=l.entity_id,
                decision_id=l.decision_id,
                ip_address=l.ip_address,
                user_agent=l.user_agent,
                extra=l.extra,
                created_at=l.created_at,
            )
        )
    return results
