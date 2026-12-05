from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from pymongo import ASCENDING, DESCENDING
from pymongo.database import Database

from app.api.deps import get_current_user, get_db, require_role
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError
from app.db.base import (
    ci_contains,
    find_many_docs,
    find_one_doc,
    insert_doc,
    not_deleted,
    update_doc_fields,
)
from app.models.identity import Role, Team, TeamJoinRequest, TeamMember, User, UserProfile
from app.schemas.auth import RoleOut, UserOut, UserProfileOut, UserProfileUpdate
from app.schemas.identity import (
    RoleAssignRequest,
    TeamCreate,
    TeamJoinRequestCreate,
    TeamJoinRequestOut,
    TeamJoinRequestReview,
    TeamMemberAdd,
    TeamMemberOut,
    TeamOut,
    UserStatusUpdate,
)
from app.services.audit_service import log_audit
from app.services.notification_service import create_notification, notify_users_with_role

router = APIRouter(tags=["users & teams"])


@router.get("/users", response_model=list[UserOut])
def list_users(
    search: str | None = None,
    role_id: UUID | None = None,
    is_active: bool | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=200),
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> list[UserOut]:
    """List users with optional search and filtering."""
    query: dict[str, Any] = not_deleted()

    if is_active is not None:
        query["is_active"] = is_active
    if role_id:
        query["role_id"] = role_id
    if search:
        pattern = ci_contains(search)
        matching_profiles = find_many_docs(
            db, "user_profiles", UserProfile, {"full_name": pattern}
        )
        matching_uids = [str(p.user_id) for p in matching_profiles]
        or_clauses: list[dict[str, Any]] = [{"email": pattern}]
        if matching_uids:
            or_clauses.append({"_id": {"$in": matching_uids}})
        query["$or"] = or_clauses

    users = find_many_docs(
        db,
        "users",
        User,
        query,
        sort=[("created_at", DESCENDING)],
        skip=skip,
        limit=limit,
    )
    results = []
    for u in users:
        role = find_one_doc(db, "roles", Role, {"_id": str(u.role_id)})
        profile = find_one_doc(db, "user_profiles", UserProfile, {"user_id": u.id})
        results.append(
            UserOut(
                id=u.id,
                email=u.email,
                role_id=u.role_id,
                role=RoleOut.model_validate(role) if role else None,
                is_active=u.is_active,
                profile=UserProfileOut.model_validate(profile) if profile else None,
                created_at=u.created_at,
                updated_at=u.updated_at,
            )
        )
    return results


@router.get("/users/roles", response_model=list[RoleOut])
def list_roles(
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> list[RoleOut]:
    """List all available system roles."""
    roles = find_many_docs(db, "roles", Role, {}, sort=[("name", ASCENDING)])
    return [RoleOut.model_validate(r) for r in roles]


@router.get("/users/{user_id}", response_model=UserOut)
def get_user_by_id(
    user_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> UserOut:
    """Retrieve details for a specific user."""
    u = find_one_doc(db, "users", User, not_deleted({"_id": str(user_id)}))
    if not u:
        raise NotFoundError(message="User not found.")

    role = find_one_doc(db, "roles", Role, {"_id": str(u.role_id)})
    profile = find_one_doc(db, "user_profiles", UserProfile, {"user_id": u.id})
    return UserOut(
        id=u.id,
        email=u.email,
        role_id=u.role_id,
        role=RoleOut.model_validate(role) if role else None,
        is_active=u.is_active,
        profile=UserProfileOut.model_validate(profile) if profile else None,
        created_at=u.created_at,
        updated_at=u.updated_at,
    )


@router.patch("/users/{user_id}/role", response_model=UserOut)
def assign_user_role(
    user_id: UUID,
    data: RoleAssignRequest,
    current_user: User = Depends(require_role("administrator")),
    db: Database = Depends(get_db),
) -> UserOut:
    """Assign a role to a user (Administrator only)."""
    u = find_one_doc(db, "users", User, not_deleted({"_id": str(user_id)}))
    if not u:
        raise NotFoundError(message="User not found.")

    target_role = find_one_doc(db, "roles", Role, {"code": data.role_code.lower()})
    if not target_role:
        raise NotFoundError(message=f"Role '{data.role_code}' does not exist.")

    old_role_id = u.role_id
    update_doc_fields(db, "users", u.id, {"role_id": target_role.id})

    log_audit(
        db=db,
        action="user_role_change",
        entity_type="user",
        entity_id=u.id,
        actor_id=current_user.id,
        extra={"old_role_id": str(old_role_id), "new_role": target_role.code},
    )

    refreshed = find_one_doc(db, "users", User, {"_id": str(u.id)}) or u
    profile = find_one_doc(db, "user_profiles", UserProfile, {"user_id": u.id})
    return UserOut(
        id=refreshed.id,
        email=refreshed.email,
        role_id=refreshed.role_id,
        role=RoleOut.model_validate(target_role),
        is_active=refreshed.is_active,
        profile=UserProfileOut.model_validate(profile) if profile else None,
        created_at=refreshed.created_at,
        updated_at=refreshed.updated_at,
    )


@router.patch("/users/{user_id}/status", response_model=UserOut)
def toggle_user_active_status(
    user_id: UUID,
    data: UserStatusUpdate,
    current_user: User = Depends(require_role("administrator")),
    db: Database = Depends(get_db),
) -> UserOut:
    """Activate or deactivate a user account (Administrator only)."""
    u = find_one_doc(db, "users", User, not_deleted({"_id": str(user_id)}))
    if not u:
        raise NotFoundError(message="User not found.")

    if u.id == current_user.id and not data.is_active:
        raise ForbiddenError(message="Administrators cannot deactivate their own account.")

    update_doc_fields(db, "users", u.id, {"is_active": data.is_active})
    log_audit(
        db=db,
        action="user_status_toggle",
        entity_type="user",
        entity_id=u.id,
        actor_id=current_user.id,
        extra={"is_active": data.is_active},
    )

    refreshed = find_one_doc(db, "users", User, {"_id": str(u.id)}) or u
    role = find_one_doc(db, "roles", Role, {"_id": str(refreshed.role_id)})
    profile = find_one_doc(db, "user_profiles", UserProfile, {"user_id": refreshed.id})
    return UserOut(
        id=refreshed.id,
        email=refreshed.email,
        role_id=refreshed.role_id,
        role=RoleOut.model_validate(role) if role else None,
        is_active=refreshed.is_active,
        profile=UserProfileOut.model_validate(profile) if profile else None,
        created_at=refreshed.created_at,
        updated_at=refreshed.updated_at,
    )


@router.put("/users/profile/me", response_model=UserProfileOut)
def update_own_profile(
    data: UserProfileUpdate,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> UserProfileOut:
    """Update profile information for the authenticated user."""
    profile = find_one_doc(db, "user_profiles", UserProfile, {"user_id": current_user.id})
    if not profile:
        profile = insert_doc(
            db,
            "user_profiles",
            UserProfile(
                user_id=current_user.id,
                full_name=data.full_name or current_user.email,
            ),
        )

    updates = {}
    if data.full_name is not None:
        updates["full_name"] = data.full_name
    if data.job_title is not None:
        updates["job_title"] = data.job_title
    if data.department is not None:
        updates["department"] = data.department
    if data.phone is not None:
        updates["phone"] = data.phone
    if updates:
        update_doc_fields(db, "user_profiles", profile.id, updates)

    refreshed = find_one_doc(db, "user_profiles", UserProfile, {"_id": str(profile.id)}) or profile
    return UserProfileOut.model_validate(refreshed)


# ---------------- TEAM ENDPOINTS ----------------

def _build_team_members_out(db: Database, team_id: UUID) -> list[TeamMemberOut]:
    memberships = find_many_docs(db, "team_members", TeamMember, {"team_id": team_id})
    m_outs: list[TeamMemberOut] = []
    for tm in memberships:
        u = find_one_doc(db, "users", User, not_deleted({"_id": str(tm.user_id)}))
        if not u:
            continue
        prof = find_one_doc(db, "user_profiles", UserProfile, {"user_id": u.id})
        role = find_one_doc(db, "roles", Role, {"_id": str(u.role_id)})
        m_outs.append(
            TeamMemberOut(
                team_id=team_id,
                user_id=u.id,
                full_name=prof.full_name if prof else u.email,
                email=u.email,
                role_code=role.code if role else "employee",
                created_at=tm.created_at,
            )
        )
    return m_outs


@router.get("/teams", response_model=list[TeamOut])
def list_teams(
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> list[TeamOut]:
    """List all active teams with their members."""
    teams = find_many_docs(db, "teams", Team, not_deleted(), sort=[("name", ASCENDING)])
    results = []
    for t in teams:
        results.append(
            TeamOut(
                id=t.id,
                name=t.name,
                description=t.description,
                created_by_id=t.created_by_id,
                members=_build_team_members_out(db, t.id),
                created_at=t.created_at,
                updated_at=t.updated_at,
            )
        )
    return results


@router.post("/teams", response_model=TeamOut, status_code=status.HTTP_201_CREATED)
def create_team(
    data: TeamCreate,
    current_user: User = Depends(require_role("administrator", "manager")),
    db: Database = Depends(get_db),
) -> TeamOut:
    """Create a new team (Administrator or Manager)."""
    team = insert_doc(
        db,
        "teams",
        Team(
            name=data.name.strip(),
            description=data.description.strip() if data.description else None,
            created_by_id=current_user.id,
        ),
    )

    member = insert_doc(db, "team_members", TeamMember(team_id=team.id, user_id=current_user.id))

    log_audit(
        db=db,
        action="team_create",
        entity_type="team",
        entity_id=team.id,
        actor_id=current_user.id,
        extra={"name": team.name},
    )

    role = find_one_doc(db, "roles", Role, {"_id": str(current_user.role_id)})
    profile = find_one_doc(db, "user_profiles", UserProfile, {"user_id": current_user.id})
    m_out = TeamMemberOut(
        team_id=team.id,
        user_id=current_user.id,
        full_name=profile.full_name if profile else current_user.email,
        email=current_user.email,
        role_code=role.code if role else "employee",
        created_at=member.created_at,
    )
    return TeamOut(
        id=team.id,
        name=team.name,
        description=team.description,
        created_by_id=team.created_by_id,
        members=[m_out],
        created_at=team.created_at,
        updated_at=team.updated_at,
    )


@router.post("/teams/{team_id}/members", status_code=status.HTTP_201_CREATED)
def add_team_member(
    team_id: UUID,
    data: TeamMemberAdd,
    current_user: User = Depends(require_role("administrator", "manager")),
    db: Database = Depends(get_db),
) -> dict:
    """Add a user as member of a team."""
    team = find_one_doc(db, "teams", Team, not_deleted({"_id": str(team_id)}))
    if not team:
        raise NotFoundError(message="Team not found.")

    user = find_one_doc(db, "users", User, not_deleted({"_id": str(data.user_id)}))
    if not user:
        raise NotFoundError(message="User not found.")

    existing = find_one_doc(
        db, "team_members", TeamMember, {"team_id": team_id, "user_id": data.user_id}
    )
    if existing:
        return {"status": "ok", "message": "User is already a member of this team."}

    insert_doc(db, "team_members", TeamMember(team_id=team_id, user_id=data.user_id))
    log_audit(
        db=db,
        action="team_member_add",
        entity_type="team",
        entity_id=team_id,
        actor_id=current_user.id,
        extra={"member_id": str(data.user_id)},
    )
    return {"status": "ok", "message": "Team member added successfully."}


@router.delete("/teams/{team_id}/members/{user_id}")
def remove_team_member(
    team_id: UUID,
    user_id: UUID,
    current_user: User = Depends(require_role("administrator", "manager")),
    db: Database = Depends(get_db),
) -> dict:
    """Remove a user from a team."""
    tm = find_one_doc(db, "team_members", TeamMember, {"team_id": team_id, "user_id": user_id})
    if not tm:
        raise NotFoundError(message="Member not found in team.")

    db["team_members"].delete_one({"_id": str(tm.id)})
    log_audit(
        db=db,
        action="team_member_remove",
        entity_type="team",
        entity_id=team_id,
        actor_id=current_user.id,
        extra={"member_id": str(user_id)},
    )
    return {"status": "ok", "message": "Team member removed."}


def build_join_request_out(db: Database, req: TeamJoinRequest) -> TeamJoinRequestOut:
    team = find_one_doc(db, "teams", Team, {"_id": str(req.team_id)})
    user = find_one_doc(db, "users", User, {"_id": str(req.user_id)})
    user_profile = find_one_doc(db, "user_profiles", UserProfile, {"user_id": req.user_id}) if user else None
    user_role = find_one_doc(db, "roles", Role, {"_id": str(user.role_id)}) if user and user.role_id else None

    reviewer = find_one_doc(db, "users", User, {"_id": str(req.reviewed_by_id)}) if req.reviewed_by_id else None
    reviewer_profile = find_one_doc(db, "user_profiles", UserProfile, {"user_id": req.reviewed_by_id}) if reviewer else None

    return TeamJoinRequestOut(
        id=req.id,
        team_id=req.team_id,
        team_name=team.name if team else "Unknown Team",
        user_id=req.user_id,
        user_name=user_profile.full_name if user_profile and user_profile.full_name else (user.email if user else "Unknown"),
        user_email=user.email if user else "",
        user_role_code=user_role.code if user_role else "employee",
        reason=req.reason,
        status=req.status,
        reviewed_by_id=req.reviewed_by_id,
        reviewed_by_name=reviewer_profile.full_name if reviewer_profile and reviewer_profile.full_name else (reviewer.email if reviewer else None),
        reviewed_at=req.reviewed_at,
        response_note=req.response_note,
        created_at=req.created_at,
    )


@router.post("/teams/{team_id}/join-requests", response_model=TeamJoinRequestOut, status_code=status.HTTP_201_CREATED)
def submit_team_join_request(
    team_id: UUID,
    data: TeamJoinRequestCreate,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> TeamJoinRequestOut:
    """Submit a request to join an organizational team."""
    team = find_one_doc(db, "teams", Team, not_deleted({"_id": str(team_id)}))
    if not team:
        raise NotFoundError(message="Team not found.")

    is_member = find_one_doc(
        db, "team_members", TeamMember, {"team_id": team_id, "user_id": current_user.id}
    )
    if is_member:
        raise ConflictError(message="You are already a member of this team.")

    pending_req = find_one_doc(
        db,
        "team_join_requests",
        TeamJoinRequest,
        {"team_id": team_id, "user_id": current_user.id, "status": "pending"},
    )
    if pending_req:
        raise ConflictError(message="You already have a pending join request for this team.")

    join_req = insert_doc(
        db,
        "team_join_requests",
        TeamJoinRequest(
            team_id=team_id,
            user_id=current_user.id,
            reason=data.reason,
            status="pending",
        ),
    )

    profile = find_one_doc(db, "user_profiles", UserProfile, {"user_id": current_user.id})
    user_display = profile.full_name if profile and profile.full_name else current_user.email

    notify_users_with_role(
        db=db,
        role_codes=["administrator", "manager"],
        type="team_join_request",
        title=f"New Team Join Request: {team.name}",
        body=f"{user_display} has requested to join {team.name}.",
        payload={"team_id": str(team.id), "request_id": str(join_req.id)},
        exclude_user_id=current_user.id,
    )

    log_audit(
        db=db,
        action="team_join_request_created",
        entity_type="team",
        entity_id=team_id,
        actor_id=current_user.id,
        extra={"request_id": str(join_req.id), "reason": data.reason},
    )

    return build_join_request_out(db, join_req)


@router.get("/teams/join-requests", response_model=list[TeamJoinRequestOut])
def list_team_join_requests(
    team_id: UUID | None = None,
    status_filter: str | None = Query(default=None, alias="status"),
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> list[TeamJoinRequestOut]:
    """List team join requests."""
    role = find_one_doc(db, "roles", Role, {"_id": str(current_user.role_id)})
    is_governance = role and role.code in ["administrator", "manager"]

    query: dict[str, Any] = {}
    if not is_governance:
        query["user_id"] = current_user.id
    if team_id:
        query["team_id"] = team_id
    if status_filter:
        query["status"] = status_filter

    requests = find_many_docs(
        db,
        "team_join_requests",
        TeamJoinRequest,
        query,
        sort=[("created_at", DESCENDING)],
    )
    return [build_join_request_out(db, r) for r in requests]


@router.post("/teams/join-requests/{request_id}/review", response_model=TeamJoinRequestOut)
def review_team_join_request(
    request_id: UUID,
    data: TeamJoinRequestReview,
    current_user: User = Depends(require_role("administrator", "manager")),
    db: Database = Depends(get_db),
) -> TeamJoinRequestOut:
    """Approve or reject a team join request (Manager & Admin only)."""
    join_req = find_one_doc(db, "team_join_requests", TeamJoinRequest, {"_id": str(request_id)})
    if not join_req:
        raise NotFoundError(message="Join request not found.")

    if join_req.status != "pending":
        raise ConflictError(message=f"Join request is already {join_req.status}.")

    team = find_one_doc(db, "teams", Team, {"_id": str(join_req.team_id)})
    team_name = team.name if team else "the team"

    now = datetime.now(UTC)
    new_status = "approved" if data.action == "approve" else "rejected"
    update_doc_fields(
        db,
        "team_join_requests",
        join_req.id,
        {
            "reviewed_by_id": current_user.id,
            "reviewed_at": now,
            "response_note": data.response_note,
            "status": new_status,
        },
    )

    if data.action == "approve":
        existing_member = find_one_doc(
            db, "team_members", TeamMember, {"team_id": join_req.team_id, "user_id": join_req.user_id}
        )
        if not existing_member:
            insert_doc(db, "team_members", TeamMember(team_id=join_req.team_id, user_id=join_req.user_id))

        create_notification(
            db=db,
            user_id=join_req.user_id,
            type="team_join_approved",
            title=f"Welcome to {team_name}!",
            body=f"Your request to join {team_name} was approved." + (f" Note: {data.response_note}" if data.response_note else ""),
            payload={"team_id": str(join_req.team_id), "request_id": str(join_req.id)},
        )

        log_audit(
            db=db,
            action="team_join_request_approved",
            entity_type="team",
            entity_id=join_req.team_id,
            actor_id=current_user.id,
            extra={"user_id": str(join_req.user_id), "request_id": str(join_req.id)},
        )
    else:
        create_notification(
            db=db,
            user_id=join_req.user_id,
            type="team_join_rejected",
            title=f"Join Request Declined: {team_name}",
            body=f"Your request to join {team_name} was declined." + (f" Reason: {data.response_note}" if data.response_note else ""),
            payload={"team_id": str(join_req.team_id), "request_id": str(join_req.id)},
        )

        log_audit(
            db=db,
            action="team_join_request_rejected",
            entity_type="team",
            entity_id=join_req.team_id,
            actor_id=current_user.id,
            extra={"user_id": str(join_req.user_id), "request_id": str(join_req.id), "note": data.response_note},
        )

    refreshed = find_one_doc(db, "team_join_requests", TeamJoinRequest, {"_id": str(join_req.id)}) or join_req
    return build_join_request_out(db, refreshed)


@router.delete("/teams/join-requests/{request_id}")
def cancel_team_join_request(
    request_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> dict:
    """Cancel a pending join request."""
    join_req = find_one_doc(db, "team_join_requests", TeamJoinRequest, {"_id": str(request_id)})
    if not join_req:
        raise NotFoundError(message="Join request not found.")

    role = find_one_doc(db, "roles", Role, {"_id": str(current_user.role_id)})
    is_admin = role and role.code == "administrator"

    if join_req.user_id != current_user.id and not is_admin:
        raise ForbiddenError(message="You can only cancel your own join requests.")

    if join_req.status != "pending" and not is_admin:
        raise ConflictError(message="Only pending requests can be cancelled.")

    db["team_join_requests"].delete_one({"_id": str(join_req.id)})
    log_audit(
        db=db,
        action="team_join_request_cancelled",
        entity_type="team",
        entity_id=join_req.team_id,
        actor_id=current_user.id,
        extra={"request_id": str(request_id)},
    )
    return {"status": "ok", "message": "Join request cancelled successfully."}


@router.get("/teams/{team_id}", response_model=TeamOut)
def get_team(
    team_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> TeamOut:
    """Get single team details with members."""
    t = find_one_doc(db, "teams", Team, not_deleted({"_id": str(team_id)}))
    if not t:
        raise NotFoundError(message="Team not found.")

    return TeamOut(
        id=t.id,
        name=t.name,
        description=t.description,
        created_by_id=t.created_by_id,
        members=_build_team_members_out(db, t.id),
        created_at=t.created_at,
        updated_at=t.updated_at,
    )
