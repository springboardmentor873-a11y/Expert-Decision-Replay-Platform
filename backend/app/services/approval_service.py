from datetime import UTC, datetime
from uuid import UUID

from fastapi import HTTPException, status
from pymongo import ASCENDING
from pymongo.database import Database

from app.db.base import find_many_docs, find_one_doc, insert_doc, not_deleted, update_doc_fields
from app.models.collaboration import Approval, ApprovalStep, ApprovalWorkflow
from app.models.decision import Decision
from app.models.identity import Role, User
from app.services.audit_service import log_audit
from app.services.notification_service import create_notification, notify_users_with_role
from app.services.version_service import create_decision_snapshot


def get_default_or_first_workflow(db: Database) -> ApprovalWorkflow | None:
    """Find default approval workflow or the first active one."""
    wf = find_one_doc(db, "approval_workflows", ApprovalWorkflow, not_deleted({"is_default": True}))
    if not wf:
        wf = find_one_doc(db, "approval_workflows", ApprovalWorkflow, not_deleted())
    return wf


def ensure_default_workflow_exists(db: Database) -> ApprovalWorkflow:
    """Ensure standard 3-tier enterprise workflow (Reviewer -> Manager -> Administrator) exists in DB."""
    reviewer_role = find_one_doc(db, "roles", Role, {"code": "reviewer"})
    manager_role = find_one_doc(db, "roles", Role, {"code": "manager"})
    admin_role = find_one_doc(db, "roles", Role, {"code": "administrator"})

    wf = get_default_or_first_workflow(db)
    if not wf:
        wf = insert_doc(
            db,
            "approval_workflows",
            ApprovalWorkflow(
                name="Standard Three-Tier Enterprise Review & Administrator Sign-off",
                description="Enterprise workflow: Technical Peer Review, followed by Management Review, finalized by Administrator Authorization.",
                is_default=True,
            ),
        )

    steps = find_many_docs(
        db,
        "approval_steps",
        ApprovalStep,
        {"workflow_id": wf.id},
        sort=[("step_order", ASCENDING)],
    )

    if len(steps) < 3 and admin_role:
        if not steps:
            if reviewer_role:
                insert_doc(db, "approval_steps", ApprovalStep(workflow_id=wf.id, step_order=1, name="Peer & Technical Architecture Review", required_role_id=reviewer_role.id))
            if manager_role:
                insert_doc(db, "approval_steps", ApprovalStep(workflow_id=wf.id, step_order=2, name="Department Management Evaluation", required_role_id=manager_role.id))
            if admin_role:
                insert_doc(db, "approval_steps", ApprovalStep(workflow_id=wf.id, step_order=3, name="Executive Administrator Final Authorization", required_role_id=admin_role.id))
        else:
            has_admin = any(s.required_role_id == admin_role.id for s in steps)
            if not has_admin:
                next_order = max([s.step_order for s in steps], default=0) + 1
                insert_doc(db, "approval_steps", ApprovalStep(workflow_id=wf.id, step_order=next_order, name="Executive Administrator Final Authorization", required_role_id=admin_role.id))

    return wf


def submit_decision_for_review(db: Database, decision_id: UUID, current_user: User) -> Decision:
    """Submit a draft or changes_requested decision into the approval pipeline."""
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(decision_id)}))
    if not decision:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Decision not found")

    user_role = find_one_doc(db, "roles", Role, {"_id": str(current_user.role_id)})
    role_code = user_role.code if user_role else "employee"
    is_authorized = (decision.owner_id == current_user.id) or (role_code in ("administrator", "manager", "reviewer"))
    if not is_authorized:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to submit this decision for review.",
        )

    if decision.status not in ("draft", "changes_requested"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot submit decision currently in '{decision.status}' status.",
        )

    alt_exists = db["alternatives"].find_one({"decision_id": str(decision_id), "deleted_at": None})
    if not alt_exists:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Decision must contain at least one proposed alternative before submission.",
        )

    wf = ensure_default_workflow_exists(db)
    decision.approval_workflow_id = wf.id
    decision.status = "in_review"
    update_doc_fields(
        db,
        "decisions",
        decision_id,
        {"approval_workflow_id": wf.id, "status": "in_review"},
    )

    db["approvals"].delete_many({"decision_id": str(decision_id)})

    steps = find_many_docs(
        db,
        "approval_steps",
        ApprovalStep,
        {"workflow_id": wf.id},
        sort=[("step_order", ASCENDING)],
    )

    for idx, s in enumerate(steps):
        appr_status = "pending" if idx == 0 else "waiting"
        insert_doc(
            db,
            "approvals",
            Approval(
                decision_id=decision_id,
                approval_step_id=s.id,
                step_order=s.step_order,
                step_name=s.name,
                required_role_id=s.required_role_id,
                status=appr_status,
            ),
        )

    create_decision_snapshot(db, decision_id, current_user.id, reason="Submitted for review")
    log_audit(
        db=db,
        action="decision_submit_for_review",
        entity_type="decision",
        entity_id=decision_id,
        actor_id=current_user.id,
        decision_id=decision_id,
    )

    notify_users_with_role(
        db=db,
        role_codes=["reviewer", "administrator"],
        type="decision_submitted",
        title="Decision Submitted for Review",
        body=f"Decision '{decision.title}' has been submitted for peer review.",
        decision_id=decision_id,
        exclude_user_id=current_user.id,
    )

    return decision


def approve_decision_step(
    db: Database,
    decision_id: UUID,
    current_user: User,
    comment: str | None = None,
) -> Decision:
    """Approve the current active step in the decision approval pipeline."""
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(decision_id)}))
    if not decision:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Decision not found")

    user_role = find_one_doc(db, "roles", Role, {"_id": str(current_user.role_id)})
    role_code = user_role.code if user_role else ""

    pending_step = find_one_doc(
        db,
        "approvals",
        Approval,
        {"decision_id": decision_id, "status": "pending"},
        sort=[("step_order", ASCENDING)],
    )

    if not pending_step:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No pending approval step found for this decision.",
        )

    req_role = find_one_doc(db, "roles", Role, {"_id": str(pending_step.required_role_id)})
    if role_code != "administrator" and (not req_role or req_role.code != role_code):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"This approval step requires the '{req_role.name if req_role else 'higher'}' role.",
        )

    now = datetime.now(UTC)
    update_doc_fields(
        db,
        "approvals",
        pending_step.id,
        {
            "status": "approved",
            "actor_id": current_user.id,
            "acted_at": now,
            "comment": comment,
        },
    )

    next_step = find_one_doc(
        db,
        "approvals",
        Approval,
        {"decision_id": decision_id, "status": "waiting"},
        sort=[("step_order", ASCENDING)],
    )

    if next_step:
        update_doc_fields(db, "approvals", next_step.id, {"status": "pending"})
        decision.status = "in_approval"
        update_doc_fields(db, "decisions", decision_id, {"status": "in_approval"})

        create_decision_snapshot(
            db, decision_id, current_user.id, reason=f"Step '{pending_step.step_name}' approved by {role_code}"
        )
        log_audit(
            db=db,
            action="approval_step_approved",
            entity_type="approval",
            entity_id=pending_step.id,
            actor_id=current_user.id,
            decision_id=decision_id,
            extra={"step_order": pending_step.step_order, "comment": comment},
        )

        notify_users_with_role(
            db=db,
            role_codes=["manager", "administrator"],
            type="approval_pending_manager",
            title="Management Approval Required",
            body=f"Decision '{decision.title}' passed peer review and is awaiting management sign-off.",
            decision_id=decision_id,
        )
    else:
        decision.status = "approved"
        decision.implementation_status = "in_progress"
        update_doc_fields(
            db,
            "decisions",
            decision_id,
            {"status": "approved", "implementation_status": "in_progress"},
        )

        create_decision_snapshot(db, decision_id, current_user.id, reason="Final decision approval granted")
        log_audit(
            db=db,
            action="decision_approved",
            entity_type="decision",
            entity_id=decision_id,
            actor_id=current_user.id,
            decision_id=decision_id,
            extra={"comment": comment},
        )

        create_notification(
            db=db,
            user_id=decision.owner_id,
            type="decision_approved",
            title="Decision Approved",
            body=f"Your decision '{decision.title}' has received final approval.",
            decision_id=decision_id,
        )

    return decision


def reject_decision(
    db: Database,
    decision_id: UUID,
    current_user: User,
    comment: str | None = None,
) -> Decision:
    """Reject a decision in the approval workflow."""
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(decision_id)}))
    if not decision:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Decision not found")

    if decision.status not in ("in_review", "in_approval"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot reject decision in '{decision.status}' status.",
        )

    user_role = find_one_doc(db, "roles", Role, {"_id": str(current_user.role_id)})
    role_code = user_role.code if user_role else ""
    if role_code not in ("reviewer", "manager", "administrator"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only designated reviewers, managers, or administrators can reject decisions.",
        )

    pending_step = find_one_doc(
        db,
        "approvals",
        Approval,
        {"decision_id": decision_id, "status": "pending"},
    )
    if pending_step:
        update_doc_fields(
            db,
            "approvals",
            pending_step.id,
            {
                "status": "rejected",
                "actor_id": current_user.id,
                "acted_at": datetime.now(UTC),
                "comment": comment,
            },
        )

    decision.status = "rejected"
    decision.implementation_status = "cancelled"
    update_doc_fields(
        db,
        "decisions",
        decision_id,
        {"status": "rejected", "implementation_status": "cancelled"},
    )

    create_decision_snapshot(db, decision_id, current_user.id, reason="Decision rejected")
    log_audit(
        db=db,
        action="decision_rejected",
        entity_type="decision",
        entity_id=decision_id,
        actor_id=current_user.id,
        decision_id=decision_id,
        extra={"comment": comment},
    )

    create_notification(
        db=db,
        user_id=decision.owner_id,
        type="decision_rejected",
        title="Decision Rejected",
        body=f"Your decision '{decision.title}' was rejected. Comment: {comment or 'None'}",
        decision_id=decision_id,
    )

    return decision


def request_decision_changes(
    db: Database,
    decision_id: UUID,
    current_user: User,
    comment: str | None = None,
) -> Decision:
    """Request modifications/changes on a decision."""
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(decision_id)}))
    if not decision:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Decision not found")

    if decision.status not in ("in_review", "in_approval"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot request changes on decision in '{decision.status}' status.",
        )

    user_role = find_one_doc(db, "roles", Role, {"_id": str(current_user.role_id)})
    role_code = user_role.code if user_role else ""
    if role_code not in ("reviewer", "manager", "administrator"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only designated reviewers, managers, or administrators can request changes.",
        )

    pending_step = find_one_doc(
        db,
        "approvals",
        Approval,
        {"decision_id": decision_id, "status": "pending"},
    )
    if pending_step:
        update_doc_fields(
            db,
            "approvals",
            pending_step.id,
            {
                "status": "changes_requested",
                "actor_id": current_user.id,
                "acted_at": datetime.now(UTC),
                "comment": comment,
            },
        )

    decision.status = "changes_requested"
    update_doc_fields(db, "decisions", decision_id, {"status": "changes_requested"})

    create_decision_snapshot(db, decision_id, current_user.id, reason="Changes requested")
    log_audit(
        db=db,
        action="decision_changes_requested",
        entity_type="decision",
        entity_id=decision_id,
        actor_id=current_user.id,
        decision_id=decision_id,
        extra={"comment": comment},
    )

    create_notification(
        db=db,
        user_id=decision.owner_id,
        type="decision_changes_requested",
        title="Changes Requested on Decision",
        body=f"Feedback on '{decision.title}': {comment or 'Please review notes and update.'}",
        decision_id=decision_id,
    )

    return decision
