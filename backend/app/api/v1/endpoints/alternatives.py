from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, status
from pymongo import ASCENDING
from pymongo.database import Database

from app.api.deps import get_current_user, get_db
from app.core.exceptions import ForbiddenError, NotFoundError
from app.db.base import find_many_docs, find_one_doc, insert_doc, not_deleted, update_doc_fields
from app.models.decision import (
    Alternative,
    AlternativeEvaluation,
    Decision,
    EvaluationCriterion,
    Risk,
    Stakeholder,
)
from app.models.identity import Role, User, UserProfile
from app.schemas.alternative import (
    AlternativeCreate,
    AlternativeEvaluationOut,
    AlternativeOut,
    AlternativeUpdate,
    CriterionCreate,
    CriterionOut,
    CriterionUpdate,
    EvaluationBatchUpdate,
    EvaluationCreate,
    EvaluationMatrixOut,
    RiskCreate,
    RiskOut,
    RiskUpdate,
    StakeholderCreate,
    StakeholderOut,
)
from app.schemas.decision import DecisionSelectAlternative
from app.services.audit_service import log_audit
from app.services.decision_service import calculate_alternative_scores
from app.services.notification_service import notify_decision_stakeholders
from app.services.version_service import create_decision_snapshot

router = APIRouter(tags=["alternatives & criteria"])


def check_decision_matrix_permission(
    db: Database,
    decision: Decision,
    current_user: User,
    action_description: str = "modify decision criteria or evaluations",
) -> None:
    """Validate user permissions to alter criteria, alternatives, or evaluations based on lifecycle state and role."""
    user_role = find_one_doc(db, "roles", Role, {"_id": str(current_user.role_id)})
    role_code = user_role.code if user_role else "employee"
    is_admin = role_code == "administrator"
    is_manager = role_code == "manager"
    is_reviewer = role_code == "reviewer"
    is_owner = decision.owner_id == current_user.id

    if is_admin:
        return

    if decision.status in ("approved", "rejected", "superseded"):
        raise ForbiddenError(
            message=f"Decision is in '{decision.status}' status and is locked as an immutable record."
        )

    if decision.status == "in_approval":
        if not is_manager:
            raise ForbiddenError(
                message="Decision is in Management Approval. Only designated Managers or Administrators can evaluate or modify scores."
            )
        return

    if decision.status == "in_review":
        if not (is_reviewer or is_manager):
            raise ForbiddenError(
                message="Decision is currently in Peer Review. The author cannot alter scores or criteria while under formal review."
            )
        return

    if decision.status in ("draft", "changes_requested"):
        if not (is_owner or is_manager):
            raise ForbiddenError(
                message="You do not have permission to modify this draft decision."
            )
        return

    raise ForbiddenError(message=f"You do not have permission to {action_description}.")


# ---------------- ALTERNATIVES ----------------

@router.post("/decisions/{decision_id}/alternatives", response_model=AlternativeOut, status_code=status.HTTP_201_CREATED)
def add_alternative(
    decision_id: UUID,
    data: AlternativeCreate,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> AlternativeOut:
    """Add a proposed alternative to a decision."""
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(decision_id)}))
    if not decision:
        raise NotFoundError(message="Decision not found.")
    check_decision_matrix_permission(db, decision, current_user, "add alternative options")

    alt = insert_doc(
        db,
        "alternatives",
        Alternative(
            decision_id=decision_id,
            title=data.title.strip(),
            description=data.description.strip() if data.description else None,
            sort_order=data.sort_order,
        ),
    )

    create_decision_snapshot(db, decision_id, current_user.id, reason=f"Alternative '{alt.title}' added")
    log_audit(
        db=db,
        action="alternative_create",
        entity_type="alternative",
        entity_id=alt.id,
        actor_id=current_user.id,
        decision_id=decision_id,
    )
    notify_decision_stakeholders(
        db=db,
        decision_id=decision_id,
        type="alternative_added",
        title=f"New Alternative Added: {alt.title}",
        body=f"A new candidate solution '{alt.title}' was added to '{decision.title}'.",
        payload={"decision_id": str(decision_id), "alternative_id": str(alt.id)},
        exclude_user_id=current_user.id,
    )

    ao = AlternativeOut.model_validate(alt)
    ao.total_score = None
    return ao


@router.put("/alternatives/{alt_id}", response_model=AlternativeOut)
def update_alternative(
    alt_id: UUID,
    data: AlternativeUpdate,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> AlternativeOut:
    """Update an alternative."""
    alt = find_one_doc(db, "alternatives", Alternative, not_deleted({"_id": str(alt_id)}))
    if not alt:
        raise NotFoundError(message="Alternative not found.")
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(alt.decision_id)}))
    if not decision:
        raise NotFoundError(message="Decision not found.")
    check_decision_matrix_permission(db, decision, current_user, "update alternative options")

    updates = {}
    if data.title is not None:
        alt.title = data.title.strip()
        updates["title"] = alt.title
    if data.description is not None:
        alt.description = data.description.strip()
        updates["description"] = alt.description
    if data.sort_order is not None:
        alt.sort_order = data.sort_order
        updates["sort_order"] = alt.sort_order
    if data.is_selected is not None:
        alt.is_selected = data.is_selected
        updates["is_selected"] = alt.is_selected
    if updates:
        update_doc_fields(db, "alternatives", alt.id, updates)

    create_decision_snapshot(db, alt.decision_id, current_user.id, reason=f"Alternative '{alt.title}' updated")
    log_audit(
        db=db,
        action="alternative_update",
        entity_type="alternative",
        entity_id=alt.id,
        actor_id=current_user.id,
        decision_id=alt.decision_id,
    )

    refreshed = find_one_doc(db, "alternatives", Alternative, {"_id": str(alt.id)}) or alt
    scores = calculate_alternative_scores(db, alt.decision_id)
    ao = AlternativeOut.model_validate(refreshed)
    ao.total_score = scores.get(alt.id)
    return ao


@router.delete("/alternatives/{alt_id}")
def delete_alternative(
    alt_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> dict:
    """Soft delete an alternative."""
    alt = find_one_doc(db, "alternatives", Alternative, not_deleted({"_id": str(alt_id)}))
    if not alt:
        raise NotFoundError(message="Alternative not found.")
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(alt.decision_id)}))
    if not decision:
        raise NotFoundError(message="Decision not found.")
    check_decision_matrix_permission(db, decision, current_user, "delete alternative options")

    update_doc_fields(db, "alternatives", alt.id, {"deleted_at": datetime.now(UTC)})
    create_decision_snapshot(db, alt.decision_id, current_user.id, reason=f"Alternative '{alt.title}' deleted")
    log_audit(
        db=db,
        action="alternative_delete",
        entity_type="alternative",
        entity_id=alt.id,
        actor_id=current_user.id,
        decision_id=alt.decision_id,
    )
    return {"status": "ok", "message": "Alternative deleted."}


@router.post("/decisions/{decision_id}/select-alternative", response_model=AlternativeOut)
def select_decision_alternative(
    decision_id: UUID,
    data: DecisionSelectAlternative,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> AlternativeOut:
    """Set the chosen alternative for the decision."""
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(decision_id)}))
    if not decision:
        raise NotFoundError(message="Decision not found.")
    check_decision_matrix_permission(db, decision, current_user, "select designated alternative")

    target_alt = find_one_doc(
        db,
        "alternatives",
        Alternative,
        {"_id": str(data.alternative_id), "decision_id": decision_id},
    )
    if not target_alt:
        raise NotFoundError(message="Selected alternative not found.")

    db["alternatives"].update_many(
        {"decision_id": str(decision_id)},
        {"$set": {"is_selected": False, "updated_at": datetime.now(UTC)}},
    )
    update_doc_fields(db, "alternatives", target_alt.id, {"is_selected": True})
    update_doc_fields(db, "decisions", decision_id, {"selected_alternative_id": data.alternative_id})

    create_decision_snapshot(db, decision_id, current_user.id, reason=f"Alternative '{target_alt.title}' selected")
    log_audit(
        db=db,
        action="alternative_select",
        entity_type="decision",
        entity_id=decision_id,
        actor_id=current_user.id,
        decision_id=decision_id,
        extra={"selected_alternative_id": str(data.alternative_id)},
    )
    notify_decision_stakeholders(
        db=db,
        decision_id=decision_id,
        type="alternative_selected",
        title=f"Option Selected: {target_alt.title}",
        body=f"'{target_alt.title}' was selected as the designated decision choice for '{decision.title}'.",
        payload={"decision_id": str(decision_id), "alternative_id": str(target_alt.id)},
        exclude_user_id=current_user.id,
    )

    refreshed = find_one_doc(db, "alternatives", Alternative, {"_id": str(target_alt.id)}) or target_alt
    scores = calculate_alternative_scores(db, decision_id)
    ao = AlternativeOut.model_validate(refreshed)
    ao.total_score = scores.get(target_alt.id)
    return ao


# ---------------- EVALUATION CRITERIA ----------------

@router.post("/decisions/{decision_id}/criteria", response_model=CriterionOut, status_code=status.HTTP_201_CREATED)
def add_criterion(
    decision_id: UUID,
    data: CriterionCreate,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> CriterionOut:
    """Add an evaluation criterion."""
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(decision_id)}))
    if not decision:
        raise NotFoundError(message="Decision not found.")
    check_decision_matrix_permission(db, decision, current_user, "add evaluation criteria")

    crit = insert_doc(
        db,
        "evaluation_criteria",
        EvaluationCriterion(
            decision_id=decision_id,
            name=data.name.strip(),
            description=data.description.strip() if data.description else None,
            weight=data.weight,
            sort_order=data.sort_order,
        ),
    )

    create_decision_snapshot(db, decision_id, current_user.id, reason=f"Criterion '{crit.name}' added")
    log_audit(
        db=db,
        action="criterion_create",
        entity_type="criterion",
        entity_id=crit.id,
        actor_id=current_user.id,
        decision_id=decision_id,
    )
    return CriterionOut.model_validate(crit)


@router.put("/criteria/{crit_id}", response_model=CriterionOut)
def update_criterion(
    crit_id: UUID,
    data: CriterionUpdate,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> CriterionOut:
    """Update criterion name, weight, or sort order."""
    crit = find_one_doc(db, "evaluation_criteria", EvaluationCriterion, not_deleted({"_id": str(crit_id)}))
    if not crit:
        raise NotFoundError(message="Criterion not found.")
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(crit.decision_id)}))
    if not decision:
        raise NotFoundError(message="Decision not found.")
    check_decision_matrix_permission(db, decision, current_user, "update evaluation criteria")

    updates = {}
    if data.name is not None:
        crit.name = data.name.strip()
        updates["name"] = crit.name
    if data.description is not None:
        crit.description = data.description.strip()
        updates["description"] = crit.description
    if data.weight is not None:
        crit.weight = data.weight
        updates["weight"] = crit.weight
    if data.sort_order is not None:
        crit.sort_order = data.sort_order
        updates["sort_order"] = crit.sort_order
    if updates:
        update_doc_fields(db, "evaluation_criteria", crit.id, updates)

    create_decision_snapshot(db, crit.decision_id, current_user.id, reason=f"Criterion '{crit.name}' updated")
    log_audit(
        db=db,
        action="criterion_update",
        entity_type="criterion",
        entity_id=crit.id,
        actor_id=current_user.id,
        decision_id=crit.decision_id,
    )
    refreshed = find_one_doc(db, "evaluation_criteria", EvaluationCriterion, {"_id": str(crit.id)}) or crit
    return CriterionOut.model_validate(refreshed)


@router.delete("/criteria/{crit_id}")
def delete_criterion(
    crit_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> dict:
    """Soft delete an evaluation criterion."""
    crit = find_one_doc(db, "evaluation_criteria", EvaluationCriterion, not_deleted({"_id": str(crit_id)}))
    if not crit:
        raise NotFoundError(message="Criterion not found.")
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(crit.decision_id)}))
    if not decision:
        raise NotFoundError(message="Decision not found.")
    check_decision_matrix_permission(db, decision, current_user, "delete evaluation criteria")

    update_doc_fields(db, "evaluation_criteria", crit.id, {"deleted_at": datetime.now(UTC)})
    create_decision_snapshot(db, crit.decision_id, current_user.id, reason=f"Criterion '{crit.name}' deleted")
    log_audit(
        db=db,
        action="criterion_delete",
        entity_type="criterion",
        entity_id=crit.id,
        actor_id=current_user.id,
        decision_id=crit.decision_id,
    )
    return {"status": "ok", "message": "Criterion deleted."}


# ---------------- EVALUATIONS MATRIX ----------------

@router.post("/decisions/{decision_id}/evaluations", response_model=AlternativeEvaluationOut)
def record_evaluation(
    decision_id: UUID,
    data: EvaluationCreate,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> AlternativeEvaluationOut:
    """Record or update a score for an alternative under a criterion."""
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(decision_id)}))
    if not decision:
        raise NotFoundError(message="Decision not found.")
    check_decision_matrix_permission(db, decision, current_user, "record evaluation score")

    eval_record = find_one_doc(
        db,
        "alternative_evaluations",
        AlternativeEvaluation,
        {
            "decision_id": decision_id,
            "alternative_id": data.alternative_id,
            "criterion_id": data.criterion_id,
        },
    )
    if not eval_record:
        eval_record = insert_doc(
            db,
            "alternative_evaluations",
            AlternativeEvaluation(
                decision_id=decision_id,
                alternative_id=data.alternative_id,
                criterion_id=data.criterion_id,
                score=data.score,
                notes=data.notes,
                evaluated_by_id=current_user.id,
            ),
        )
    else:
        update_doc_fields(
            db,
            "alternative_evaluations",
            eval_record.id,
            {
                "score": data.score,
                "notes": data.notes,
                "evaluated_by_id": current_user.id,
            },
        )
        eval_record = find_one_doc(db, "alternative_evaluations", AlternativeEvaluation, {"_id": str(eval_record.id)}) or eval_record

    return AlternativeEvaluationOut.model_validate(eval_record)


@router.post("/decisions/{decision_id}/evaluations/batch", response_model=list[AlternativeEvaluationOut])
def batch_record_evaluations(
    decision_id: UUID,
    data: EvaluationBatchUpdate,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> list[AlternativeEvaluationOut]:
    """Batch update alternative evaluation matrix scores."""
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(decision_id)}))
    if not decision:
        raise NotFoundError(message="Decision not found.")
    check_decision_matrix_permission(db, decision, current_user, "save evaluation matrix scores")

    results = []
    for item in data.evaluations:
        eval_record = find_one_doc(
            db,
            "alternative_evaluations",
            AlternativeEvaluation,
            {
                "decision_id": decision_id,
                "alternative_id": item.alternative_id,
                "criterion_id": item.criterion_id,
            },
        )
        if not eval_record:
            eval_record = insert_doc(
                db,
                "alternative_evaluations",
                AlternativeEvaluation(
                    decision_id=decision_id,
                    alternative_id=item.alternative_id,
                    criterion_id=item.criterion_id,
                    score=item.score,
                    notes=item.notes,
                    evaluated_by_id=current_user.id,
                ),
            )
        else:
            update_doc_fields(
                db,
                "alternative_evaluations",
                eval_record.id,
                {
                    "score": item.score,
                    "notes": item.notes,
                    "evaluated_by_id": current_user.id,
                },
            )
            eval_record = find_one_doc(db, "alternative_evaluations", AlternativeEvaluation, {"_id": str(eval_record.id)}) or eval_record
        results.append(AlternativeEvaluationOut.model_validate(eval_record))

    create_decision_snapshot(db, decision_id, current_user.id, reason="Evaluation scores updated")
    log_audit(
        db=db,
        action="evaluations_batch_update",
        entity_type="decision",
        entity_id=decision_id,
        actor_id=current_user.id,
        decision_id=decision_id,
    )
    dec_title = decision.title if decision else "Decision"
    notify_decision_stakeholders(
        db=db,
        decision_id=decision_id,
        type="evaluations_updated",
        title=f"Evaluation Scores Saved: {dec_title}",
        body=f"Comparative matrix evaluation scores and weighted rankings were updated for '{dec_title}'.",
        payload={"decision_id": str(decision_id)},
        exclude_user_id=current_user.id,
    )
    return results


@router.get("/decisions/{decision_id}/evaluation-matrix", response_model=EvaluationMatrixOut)
def get_evaluation_matrix(
    decision_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> EvaluationMatrixOut:
    """Get the full comparative evaluation matrix."""
    scores = calculate_alternative_scores(db, decision_id)

    alts = find_many_docs(
        db,
        "alternatives",
        Alternative,
        not_deleted({"decision_id": decision_id}),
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
        not_deleted({"decision_id": decision_id}),
        sort=[("sort_order", ASCENDING)],
    )
    crit_outs = [CriterionOut.model_validate(c) for c in crits]

    evals = find_many_docs(
        db, "alternative_evaluations", AlternativeEvaluation, {"decision_id": decision_id}
    )
    eval_outs = []
    for e in evals:
        eo = AlternativeEvaluationOut.model_validate(e)
        if e.evaluated_by_id:
            eval_user = find_one_doc(db, "users", User, {"_id": str(e.evaluated_by_id)})
            if eval_user:
                profile = find_one_doc(db, "user_profiles", UserProfile, {"user_id": eval_user.id})
                role = find_one_doc(db, "roles", Role, {"_id": str(eval_user.role_id)})
                eo.evaluated_by_name = profile.full_name if profile and profile.full_name else eval_user.email
                eo.evaluated_by_role = role.name if role else None
        eval_outs.append(eo)

    return EvaluationMatrixOut(criteria=crit_outs, alternatives=alt_outs, evaluations=eval_outs)


# ---------------- RISKS ----------------

@router.post("/decisions/{decision_id}/risks", response_model=RiskOut, status_code=status.HTTP_201_CREATED)
def add_risk(
    decision_id: UUID,
    data: RiskCreate,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> RiskOut:
    """Add a risk and mitigation strategy to a decision."""
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(decision_id)}))
    if not decision:
        raise NotFoundError(message="Decision not found.")
    check_decision_matrix_permission(db, decision, current_user, "add risk assessments")

    risk = insert_doc(
        db,
        "risks",
        Risk(
            decision_id=decision_id,
            title=data.title.strip(),
            description=data.description.strip() if data.description else None,
            severity=data.severity,
            likelihood=data.likelihood,
            mitigation=data.mitigation.strip() if data.mitigation else None,
        ),
    )

    create_decision_snapshot(db, decision_id, current_user.id, reason=f"Risk '{risk.title}' added")
    log_audit(
        db=db,
        action="risk_create",
        entity_type="risk",
        entity_id=risk.id,
        actor_id=current_user.id,
        decision_id=decision_id,
    )
    return RiskOut.model_validate(risk)


@router.put("/risks/{risk_id}", response_model=RiskOut)
def update_risk(
    risk_id: UUID,
    data: RiskUpdate,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> RiskOut:
    """Update risk details."""
    risk = find_one_doc(db, "risks", Risk, not_deleted({"_id": str(risk_id)}))
    if not risk:
        raise NotFoundError(message="Risk not found.")
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(risk.decision_id)}))
    if not decision:
        raise NotFoundError(message="Decision not found.")
    check_decision_matrix_permission(db, decision, current_user, "update risk assessments")

    updates = {}
    if data.title is not None:
        risk.title = data.title.strip()
        updates["title"] = risk.title
    if data.description is not None:
        risk.description = data.description.strip()
        updates["description"] = risk.description
    if data.severity is not None:
        risk.severity = data.severity
        updates["severity"] = risk.severity
    if data.likelihood is not None:
        risk.likelihood = data.likelihood
        updates["likelihood"] = risk.likelihood
    if data.mitigation is not None:
        risk.mitigation = data.mitigation.strip()
        updates["mitigation"] = risk.mitigation
    if updates:
        update_doc_fields(db, "risks", risk.id, updates)

    create_decision_snapshot(db, risk.decision_id, current_user.id, reason=f"Risk '{risk.title}' updated")
    log_audit(
        db=db,
        action="risk_update",
        entity_type="risk",
        entity_id=risk.id,
        actor_id=current_user.id,
        decision_id=risk.decision_id,
    )
    refreshed = find_one_doc(db, "risks", Risk, {"_id": str(risk.id)}) or risk
    return RiskOut.model_validate(refreshed)


@router.delete("/risks/{risk_id}")
def delete_risk(
    risk_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> dict:
    """Soft delete a risk."""
    risk = find_one_doc(db, "risks", Risk, not_deleted({"_id": str(risk_id)}))
    if not risk:
        raise NotFoundError(message="Risk not found.")
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(risk.decision_id)}))
    if not decision:
        raise NotFoundError(message="Decision not found.")
    check_decision_matrix_permission(db, decision, current_user, "delete risk assessments")

    update_doc_fields(db, "risks", risk.id, {"deleted_at": datetime.now(UTC)})
    create_decision_snapshot(db, risk.decision_id, current_user.id, reason=f"Risk '{risk.title}' deleted")
    log_audit(
        db=db,
        action="risk_delete",
        entity_type="risk",
        entity_id=risk.id,
        actor_id=current_user.id,
        decision_id=risk.decision_id,
    )
    return {"status": "ok", "message": "Risk deleted."}


# ---------------- STAKEHOLDERS ----------------

@router.post("/decisions/{decision_id}/stakeholders", response_model=StakeholderOut, status_code=status.HTTP_201_CREATED)
def add_stakeholder(
    decision_id: UUID,
    data: StakeholderCreate,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> StakeholderOut:
    """Add a stakeholder to the decision."""
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(decision_id)}))
    if not decision:
        raise NotFoundError(message="Decision not found.")
    check_decision_matrix_permission(db, decision, current_user, "add stakeholders")

    st = insert_doc(
        db,
        "stakeholders",
        Stakeholder(
            decision_id=decision_id,
            user_id=data.user_id,
            display_name=data.display_name.strip(),
            stakeholder_role=data.stakeholder_role.strip() if data.stakeholder_role else None,
        ),
    )

    create_decision_snapshot(db, decision_id, current_user.id, reason=f"Stakeholder '{st.display_name}' added")
    log_audit(
        db=db,
        action="stakeholder_add",
        entity_type="stakeholder",
        entity_id=st.id,
        actor_id=current_user.id,
        decision_id=decision_id,
    )
    return StakeholderOut.model_validate(st)


@router.delete("/stakeholders/{stakeholder_id}")
def delete_stakeholder(
    stakeholder_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> dict:
    """Soft delete a stakeholder."""
    st = find_one_doc(db, "stakeholders", Stakeholder, not_deleted({"_id": str(stakeholder_id)}))
    if not st:
        raise NotFoundError(message="Stakeholder not found.")
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(st.decision_id)}))
    if not decision:
        raise NotFoundError(message="Decision not found.")
    check_decision_matrix_permission(db, decision, current_user, "delete stakeholders")

    update_doc_fields(db, "stakeholders", st.id, {"deleted_at": datetime.now(UTC)})
    create_decision_snapshot(db, st.decision_id, current_user.id, reason=f"Stakeholder '{st.display_name}' deleted")
    log_audit(
        db=db,
        action="stakeholder_remove",
        entity_type="stakeholder",
        entity_id=st.id,
        actor_id=current_user.id,
        decision_id=st.decision_id,
    )
    return {"status": "ok", "message": "Stakeholder removed."}
