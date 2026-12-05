from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from pymongo import ASCENDING, DESCENDING
from pymongo.database import Database

from app.api.deps import get_current_user, get_db, require_role
from app.core.exceptions import ForbiddenError, NotFoundError
from app.db.base import ci_contains, find_many_docs, find_one_doc, insert_doc, not_deleted, update_doc_fields
from app.models.decision import Decision, DecisionVersion
from app.models.identity import Role, User
from app.models.taxonomy import DecisionCategory, DecisionTag, DecisionTagLink
from app.schemas.decision import (
    DecisionCreate,
    DecisionDetailOut,
    DecisionOut,
    DecisionOutcomeUpdate,
    DecisionUpdate,
    DecisionVersionDiffOut,
    DecisionVersionOut,
)
from app.schemas.taxonomy import CategoryCreate, CategoryOut, TagCreate, TagOut
from app.services.audit_service import log_audit
from app.services.decision_service import build_decision_detail_out, build_decision_out
from app.services.notification_service import notify_decision_stakeholders
from app.services.version_service import compare_decision_versions, create_decision_snapshot

router = APIRouter(prefix="/decisions", tags=["decisions"])


# ---------------- TAXONOMY ----------------

@router.get("/categories", response_model=list[CategoryOut])
def list_categories(
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> list[CategoryOut]:
    """List all active decision categories."""
    cats = find_many_docs(
        db, "decision_categories", DecisionCategory, not_deleted(), sort=[("name", ASCENDING)]
    )
    return [CategoryOut.model_validate(c) for c in cats]


@router.post("/categories", response_model=CategoryOut, status_code=status.HTTP_201_CREATED)
def create_category(
    data: CategoryCreate,
    current_user: User = Depends(require_role("administrator", "manager")),
    db: Database = Depends(get_db),
) -> CategoryOut:
    """Create a new decision category."""
    slug = data.slug or data.name.lower().replace(" ", "-").replace("&", "and")
    cat = insert_doc(
        db,
        "decision_categories",
        DecisionCategory(
            name=data.name.strip(),
            slug=slug[:120],
            description=data.description.strip() if data.description else None,
        ),
    )
    return CategoryOut.model_validate(cat)


@router.get("/tags", response_model=list[TagOut])
def list_tags(
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> list[TagOut]:
    """List all active decision tags."""
    tags = find_many_docs(
        db, "decision_tags", DecisionTag, not_deleted(), sort=[("name", ASCENDING)]
    )
    return [TagOut.model_validate(t) for t in tags]


@router.post("/tags", response_model=TagOut, status_code=status.HTTP_201_CREATED)
def create_tag(
    data: TagCreate,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> TagOut:
    """Create a decision tag."""
    slug = (data.slug or data.name.lower().replace(" ", "-"))[:80]
    existing = find_one_doc(db, "decision_tags", DecisionTag, {"slug": slug})
    if existing:
        return TagOut.model_validate(existing)

    tag = insert_doc(db, "decision_tags", DecisionTag(name=data.name.strip(), slug=slug))
    return TagOut.model_validate(tag)


# ---------------- DECISIONS CRUD ----------------

@router.get("", response_model=list[DecisionOut])
def list_decisions(
    category_id: UUID | None = None,
    status: str | None = None,
    team_id: UUID | None = None,
    owner_id: UUID | None = None,
    tag_id: UUID | None = None,
    search: str | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> list[DecisionOut]:
    """List decisions with multi-faceted filtering, search, and pagination."""
    query: dict[str, Any] = not_deleted()

    if category_id:
        query["category_id"] = category_id
    if status:
        query["status"] = status
    if team_id:
        query["team_id"] = team_id
    if owner_id:
        query["owner_id"] = owner_id
    if tag_id:
        links = find_many_docs(db, "decision_tag_links", DecisionTagLink, {"tag_id": tag_id})
        dec_ids = [str(l.decision_id) for l in links]
        if not dec_ids:
            return []
        query["_id"] = {"$in": dec_ids}
    if search:
        pattern = ci_contains(search)
        query["$or"] = [{"title": pattern}, {"problem_statement": pattern}]

    decisions = find_many_docs(
        db,
        "decisions",
        Decision,
        query,
        sort=[("created_at", DESCENDING)],
        skip=skip,
        limit=limit,
    )
    return [build_decision_out(db, d) for d in decisions]


@router.post("", response_model=DecisionDetailOut, status_code=status.HTTP_201_CREATED)
def create_decision(
    data: DecisionCreate,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> DecisionDetailOut:
    """Create a new decision record in DRAFT status."""
    decision = insert_doc(
        db,
        "decisions",
        Decision(
            owner_id=current_user.id,
            category_id=data.category_id,
            team_id=data.team_id,
            title=data.title.strip(),
            problem_statement=data.problem_statement.strip(),
            status="draft",
            implementation_status="not_started",
            current_version_no=0,
        ),
    )

    for tag_id in data.tag_ids:
        insert_doc(db, "decision_tag_links", DecisionTagLink(decision_id=decision.id, tag_id=tag_id))

    create_decision_snapshot(db, decision.id, current_user.id, reason="Initial creation")
    log_audit(
        db=db,
        action="decision_create",
        entity_type="decision",
        entity_id=decision.id,
        actor_id=current_user.id,
        decision_id=decision.id,
        extra={"title": decision.title},
    )

    refreshed = find_one_doc(db, "decisions", Decision, {"_id": str(decision.id)}) or decision
    return build_decision_detail_out(db, refreshed)


@router.get("/{decision_id}", response_model=DecisionDetailOut)
def get_decision_detail(
    decision_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> DecisionDetailOut:
    """Get complete case file for a single decision."""
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(decision_id)}))
    if not decision:
        raise NotFoundError(message="Decision not found.")
    return build_decision_detail_out(db, decision)


@router.put("/{decision_id}", response_model=DecisionDetailOut)
def update_decision(
    decision_id: UUID,
    data: DecisionUpdate,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> DecisionDetailOut:
    """Update decision problem, category, or team (automatically creates a new version)."""
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(decision_id)}))
    if not decision:
        raise NotFoundError(message="Decision not found.")

    user_role = find_one_doc(db, "roles", Role, {"_id": str(current_user.role_id)})
    is_admin = user_role and user_role.code == "administrator"
    if decision.owner_id != current_user.id and not is_admin:
        raise ForbiddenError(message="You can only edit decisions you own.")

    updates: dict[str, Any] = {}
    if data.title is not None:
        decision.title = data.title.strip()
        updates["title"] = decision.title
    if data.problem_statement is not None:
        decision.problem_statement = data.problem_statement.strip()
        updates["problem_statement"] = decision.problem_statement
    if data.category_id is not None:
        decision.category_id = data.category_id
        updates["category_id"] = decision.category_id
    if data.team_id is not None:
        decision.team_id = data.team_id
        updates["team_id"] = decision.team_id
    if updates:
        update_doc_fields(db, "decisions", decision.id, updates)

    if data.tag_ids is not None:
        db["decision_tag_links"].delete_many({"decision_id": str(decision_id)})
        for tag_id in data.tag_ids:
            insert_doc(db, "decision_tag_links", DecisionTagLink(decision_id=decision.id, tag_id=tag_id))

    create_decision_snapshot(db, decision.id, current_user.id, reason="Decision details updated")
    log_audit(
        db=db,
        action="decision_update",
        entity_type="decision",
        entity_id=decision.id,
        actor_id=current_user.id,
        decision_id=decision.id,
    )
    notify_decision_stakeholders(
        db=db,
        decision_id=decision.id,
        type="decision_updated",
        title=f"Decision Updated: {decision.title}",
        body=f"Case file specifications and metadata were updated for '{decision.title}'.",
        payload={"decision_id": str(decision.id)},
        exclude_user_id=current_user.id,
    )

    refreshed = find_one_doc(db, "decisions", Decision, {"_id": str(decision.id)}) or decision
    return build_decision_detail_out(db, refreshed)


@router.delete("/{decision_id}")
def delete_decision(
    decision_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> dict:
    """Soft delete / archive a decision."""
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(decision_id)}))
    if not decision:
        raise NotFoundError(message="Decision not found.")

    user_role = find_one_doc(db, "roles", Role, {"_id": str(current_user.role_id)})
    is_admin = user_role and user_role.code == "administrator"
    if decision.owner_id != current_user.id and not is_admin:
        raise ForbiddenError(message="Only the decision owner or an administrator can archive a decision.")

    update_doc_fields(db, "decisions", decision.id, {"deleted_at": datetime.now(UTC)})
    log_audit(
        db=db,
        action="decision_archive",
        entity_type="decision",
        entity_id=decision.id,
        actor_id=current_user.id,
        decision_id=decision.id,
    )
    return {"status": "ok", "message": "Decision archived successfully."}


@router.post("/{decision_id}/outcome", response_model=DecisionDetailOut)
def record_decision_outcome(
    decision_id: UUID,
    data: DecisionOutcomeUpdate,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> DecisionDetailOut:
    """Record retrospective outcome and update implementation status."""
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(decision_id)}))
    if not decision:
        raise NotFoundError(message="Decision not found.")

    now = datetime.now(UTC)
    update_doc_fields(
        db,
        "decisions",
        decision.id,
        {
            "outcome_summary": data.outcome_summary.strip(),
            "implementation_status": data.implementation_status,
            "outcome_recorded_at": now,
            "outcome_recorded_by_id": current_user.id,
        },
    )

    create_decision_snapshot(db, decision.id, current_user.id, reason="Outcome rationale recorded")
    log_audit(
        db=db,
        action="decision_outcome_record",
        entity_type="decision",
        entity_id=decision.id,
        actor_id=current_user.id,
        decision_id=decision.id,
        extra={"implementation_status": data.implementation_status},
    )
    notify_decision_stakeholders(
        db=db,
        decision_id=decision.id,
        type="outcome_recorded",
        title=f"Outcome Rationale Recorded: {decision.title}",
        body=f"Final implementation outcome and retrospective rationale were recorded for '{decision.title}'.",
        payload={"decision_id": str(decision.id)},
        exclude_user_id=current_user.id,
    )

    refreshed = find_one_doc(db, "decisions", Decision, {"_id": str(decision.id)}) or decision
    return build_decision_detail_out(db, refreshed)


# ---------------- VERSION HISTORY & DIFF ----------------

@router.get("/{decision_id}/versions", response_model=list[DecisionVersionOut])
def get_decision_versions(
    decision_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> list[DecisionVersionOut]:
    """Retrieve all historical snapshots for a decision."""
    versions = find_many_docs(
        db,
        "decision_versions",
        DecisionVersion,
        {"decision_id": decision_id},
        sort=[("version_no", DESCENDING)],
    )
    results = []
    for v in versions:
        creator = find_one_doc(db, "users", User, {"_id": str(v.created_by_id)})
        creator_name = creator.email if creator else "System"
        results.append(
            DecisionVersionOut(
                id=v.id,
                decision_id=v.decision_id,
                version_no=v.version_no,
                reason=v.reason,
                snapshot=v.snapshot,
                created_by_id=v.created_by_id,
                created_by_name=creator_name,
                created_at=v.created_at,
            )
        )
    return results


@router.get("/{decision_id}/versions/compare", response_model=DecisionVersionDiffOut)
def compare_versions(
    decision_id: UUID,
    v1: int = Query(ge=1),
    v2: int = Query(ge=1),
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> DecisionVersionDiffOut:
    """Compare two version snapshots and generate a structured field diff."""
    try:
        diff_data = compare_decision_versions(db, decision_id, v1, v2)
    except ValueError as e:
        raise NotFoundError(message=str(e))

    return DecisionVersionDiffOut(
        decision_id=decision_id,
        v1_no=v1,
        v2_no=v2,
        differences=diff_data.get("differences", {}),
    )
