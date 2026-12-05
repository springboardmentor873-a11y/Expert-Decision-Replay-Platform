from uuid import UUID

from pymongo import ASCENDING
from pymongo.database import Database

from app.db.base import find_many_docs, find_one_doc, not_deleted
from app.models.collaboration import Approval
from app.models.decision import (
    Alternative,
    AlternativeEvaluation,
    Decision,
    EvaluationCriterion,
    Risk,
    Stakeholder,
)
from app.models.identity import Role, Team, User, UserProfile
from app.models.taxonomy import DecisionCategory, DecisionTag, DecisionTagLink
from app.schemas.alternative import (
    AlternativeOut,
    CriterionOut,
    RiskOut,
    StakeholderOut,
)
from app.schemas.decision import DecisionDetailOut, DecisionOut
from app.schemas.taxonomy import CategoryOut, TagOut


def calculate_alternative_scores(
    db: Database,
    decision_id: UUID,
) -> dict[UUID, float]:
    """Calculate weighted composite score (0-100) for all alternatives of a decision."""
    criteria = find_many_docs(
        db,
        "evaluation_criteria",
        EvaluationCriterion,
        not_deleted({"decision_id": decision_id}),
    )

    if not criteria:
        return {}

    total_weight = sum(float(c.weight) for c in criteria)
    if total_weight <= 0:
        return {}

    criteria_map = {c.id: float(c.weight) for c in criteria}

    evaluations = find_many_docs(
        db,
        "alternative_evaluations",
        AlternativeEvaluation,
        {"decision_id": decision_id},
    )

    alt_scores: dict[UUID, float] = {}
    alt_weights: dict[UUID, float] = {}

    for ev in evaluations:
        if ev.criterion_id in criteria_map:
            weight = criteria_map[ev.criterion_id]
            score = float(ev.score)
            alt_scores[ev.alternative_id] = alt_scores.get(ev.alternative_id, 0.0) + (score * weight)
            alt_weights[ev.alternative_id] = alt_weights.get(ev.alternative_id, 0.0) + weight

    result: dict[UUID, float] = {}
    for alt_id, weighted_sum in alt_scores.items():
        w = alt_weights.get(alt_id, 0.0)
        if w > 0:
            result[alt_id] = round(weighted_sum / w, 2)

    return result


def build_decision_out(db: Database, d: Decision) -> DecisionOut:
    """Build a rich DecisionOut schema object from a Decision document."""
    owner = find_one_doc(db, "users", User, {"_id": str(d.owner_id)})
    owner_profile = find_one_doc(db, "user_profiles", UserProfile, {"user_id": d.owner_id}) if owner else None
    owner_name = owner_profile.full_name if owner_profile else (owner.email if owner else "Unknown")

    category = None
    if d.category_id:
        c = find_one_doc(db, "decision_categories", DecisionCategory, {"_id": str(d.category_id)})
        if c:
            category = CategoryOut.model_validate(c)

    team_name = None
    if d.team_id:
        t = find_one_doc(db, "teams", Team, {"_id": str(d.team_id)})
        if t:
            team_name = t.name

    selected_alt_title = None
    if d.selected_alternative_id:
        sa = find_one_doc(db, "alternatives", Alternative, {"_id": str(d.selected_alternative_id)})
        if sa:
            selected_alt_title = sa.title

    links = find_many_docs(db, "decision_tag_links", DecisionTagLink, {"decision_id": d.id})
    tag_outs: list[TagOut] = []
    if links:
        tag_ids = [str(link.tag_id) for link in links]
        tags = find_many_docs(db, "decision_tags", DecisionTag, {"_id": {"$in": tag_ids}})
        tag_outs = [TagOut.model_validate(t) for t in tags]

    alt_count = db["alternatives"].count_documents(
        {"decision_id": str(d.id), "deleted_at": None}
    )

    current_approval_step = None
    current_approval_role = None
    if d.status in ("in_review", "in_approval"):
        pending_appr = find_one_doc(
            db,
            "approvals",
            Approval,
            {"decision_id": d.id, "status": "pending"},
            sort=[("step_order", ASCENDING)],
        )
        if pending_appr:
            current_approval_step = pending_appr.step_name
            req_role = find_one_doc(db, "roles", Role, {"_id": str(pending_appr.required_role_id)})
            current_approval_role = req_role.code if req_role else None

    return DecisionOut(
        id=d.id,
        title=d.title,
        problem_statement=d.problem_statement,
        status=d.status,
        implementation_status=d.implementation_status,
        current_version_no=d.current_version_no,
        owner_id=d.owner_id,
        owner_name=owner_name,
        owner_email=owner.email if owner else None,
        category_id=d.category_id,
        category=category,
        team_id=d.team_id,
        team_name=team_name,
        selected_alternative_id=d.selected_alternative_id,
        selected_alternative_title=selected_alt_title,
        outcome_summary=d.outcome_summary,
        outcome_recorded_at=d.outcome_recorded_at,
        tags=tag_outs,
        alternatives_count=alt_count,
        current_approval_step=current_approval_step,
        current_approval_role=current_approval_role,
        created_at=d.created_at,
        updated_at=d.updated_at,
    )


def build_decision_detail_out(db: Database, d: Decision) -> DecisionDetailOut:
    """Build full DecisionDetailOut with alternatives, calculated scores, criteria, risks, and stakeholders."""
    base_out = build_decision_out(db, d)
    scores = calculate_alternative_scores(db, d.id)

    alts = find_many_docs(
        db,
        "alternatives",
        Alternative,
        not_deleted({"decision_id": d.id}),
        sort=[("sort_order", ASCENDING)],
    )
    alt_outs = []
    for a in alts:
        ao = AlternativeOut.model_validate(a)
        ao.total_score = scores.get(a.id)
        alt_outs.append(ao)

    crits = find_many_docs(
        db,
        "evaluation_criteria",
        EvaluationCriterion,
        not_deleted({"decision_id": d.id}),
        sort=[("sort_order", ASCENDING)],
    )
    crit_outs = [CriterionOut.model_validate(c) for c in crits]

    risks = find_many_docs(db, "risks", Risk, not_deleted({"decision_id": d.id}))
    risk_outs = [RiskOut.model_validate(r) for r in risks]

    stakeholders = find_many_docs(
        db, "stakeholders", Stakeholder, not_deleted({"decision_id": d.id})
    )
    stakeholder_outs = [StakeholderOut.model_validate(s) for s in stakeholders]

    return DecisionDetailOut(
        **base_out.model_dump(),
        alternatives=alt_outs,
        criteria=crit_outs,
        risks=risk_outs,
        stakeholders=stakeholder_outs,
    )
