from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pymongo import DESCENDING
from pymongo.database import Database

from app.api.deps import get_current_user, get_db
from app.core.exceptions import NotFoundError
from app.db.base import find_many_docs, find_one_doc, not_deleted, update_doc_fields
from app.models.collaboration import Notification
from app.models.identity import User
from app.schemas.collaboration import NotificationCountOut, NotificationOut

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("", response_model=list[NotificationOut])
def list_notifications(
    unread_only: bool = False,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> list[NotificationOut]:
    """List notifications for currently authenticated user."""
    query = not_deleted({"user_id": current_user.id})
    if unread_only:
        query["read_at"] = None

    notifications = find_many_docs(
        db,
        "notifications",
        Notification,
        query,
        sort=[("created_at", DESCENDING)],
        skip=skip,
        limit=limit,
    )
    return [NotificationOut.model_validate(n) for n in notifications]


@router.get("/unread-count", response_model=NotificationCountOut)
def get_unread_notification_count(
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> NotificationCountOut:
    """Get the count of unread notifications for top navigation bell."""
    count = db["notifications"].count_documents(
        {"user_id": str(current_user.id), "read_at": None, "deleted_at": None}
    )
    return NotificationCountOut(unread_count=count)


@router.patch("/{notification_id}/read", response_model=NotificationOut)
def mark_notification_as_read(
    notification_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> NotificationOut:
    """Mark a notification as read."""
    n = find_one_doc(
        db,
        "notifications",
        Notification,
        not_deleted({"_id": str(notification_id), "user_id": current_user.id}),
    )
    if not n:
        raise NotFoundError(message="Notification not found.")

    if not n.read_at:
        now = datetime.now(UTC)
        n.read_at = now
        update_doc_fields(db, "notifications", n.id, {"read_at": now}, touch_updated_at=False)

    return NotificationOut.model_validate(n)


@router.post("/mark-all-read")
def mark_all_notifications_read(
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> dict:
    """Mark all unread notifications for current user as read."""
    now = datetime.now(UTC)
    result = db["notifications"].update_many(
        {"user_id": str(current_user.id), "read_at": None, "deleted_at": None},
        {"$set": {"read_at": now}},
    )
    return {"status": "ok", "message": f"{result.modified_count} notifications marked as read."}
