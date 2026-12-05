from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from pymongo.database import Database

from app.db.base import ci_exact, find_many_docs, find_one_doc, insert_doc, not_deleted
from app.models.collaboration import Notification
from app.models.decision import Decision, Stakeholder
from app.models.identity import Role, TeamMember, User


def create_notification(
    db: Database,
    user_id: UUID,
    type: str,
    title: str,
    body: str | None = None,
    decision_id: UUID | None = None,
    payload: dict[str, Any] | None = None,
) -> Notification:
    """Create an in-app notification for a user."""
    notif = Notification(
        user_id=user_id,
        decision_id=decision_id,
        type=type,
        title=title,
        body=body,
        payload=payload or {},
        created_at=datetime.now(UTC),
    )
    return insert_doc(db, "notifications", notif)


def notify_users_with_role(
    db: Database,
    role_codes: list[str],
    type: str,
    title: str,
    body: str | None = None,
    decision_id: UUID | None = None,
    payload: dict[str, Any] | None = None,
    exclude_user_id: UUID | None = None,
) -> list[Notification]:
    """Send notification to all active users having any of the specified roles."""
    roles = find_many_docs(db, "roles", Role, {"code": {"$in": role_codes}})
    role_ids = [str(r.id) for r in roles]
    if not role_ids:
        return []

    query: dict[str, Any] = not_deleted({"role_id": {"$in": role_ids}, "is_active": True})
    if exclude_user_id:
        query["_id"] = {"$ne": str(exclude_user_id)}

    users = find_many_docs(db, "users", User, query)
    created: list[Notification] = []
    for u in users:
        n = create_notification(
            db=db,
            user_id=u.id,
            type=type,
            title=title,
            body=body,
            decision_id=decision_id,
            payload=payload,
        )
        created.append(n)
    return created


def notify_decision_stakeholders(
    db: Database,
    decision_id: UUID,
    type: str,
    title: str,
    body: str | None = None,
    payload: dict[str, Any] | None = None,
    exclude_user_id: UUID | None = None,
) -> list[Notification]:
    """Notify owner, stakeholders, team members, and governance members on decision updates."""
    recipient_ids: set[UUID] = set()

    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(decision_id)}))
    if decision and decision.owner_id:
        recipient_ids.add(decision.owner_id)

    stakeholders = find_many_docs(
        db, "stakeholders", Stakeholder, not_deleted({"decision_id": decision_id})
    )
    for s in stakeholders:
        if s.user_id:
            recipient_ids.add(s.user_id)
        else:
            s_email = getattr(s, "email", None)
            if s_email:
                u = find_one_doc(db, "users", User, not_deleted({"email": ci_exact(s_email)}))
                if u:
                    recipient_ids.add(u.id)

    if decision and decision.team_id:
        team_members = find_many_docs(
            db, "team_members", TeamMember, {"team_id": decision.team_id}
        )
        for tm in team_members:
            recipient_ids.add(tm.user_id)

    gov_roles = find_many_docs(
        db, "roles", Role, {"code": {"$in": ["administrator", "manager", "reviewer"]}}
    )
    gov_role_ids = [str(r.id) for r in gov_roles]
    if gov_role_ids:
        gov_users = find_many_docs(
            db,
            "users",
            User,
            not_deleted({"role_id": {"$in": gov_role_ids}, "is_active": True}),
        )
        for g_u in gov_users:
            recipient_ids.add(g_u.id)

    if exclude_user_id:
        recipient_ids.discard(exclude_user_id)

    created: list[Notification] = []
    for uid in recipient_ids:
        n = create_notification(
            db=db,
            user_id=uid,
            type=type,
            title=title,
            body=body,
            decision_id=decision_id,
            payload=payload or {},
        )
        created.append(n)
    return created
