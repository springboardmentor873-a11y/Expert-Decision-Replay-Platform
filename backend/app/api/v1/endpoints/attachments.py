from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, File, UploadFile, status
from fastapi.responses import FileResponse
from pymongo import DESCENDING
from pymongo.database import Database

from app.api.deps import get_current_user, get_db
from app.core.exceptions import ForbiddenError, NotFoundError
from app.db.base import find_many_docs, find_one_doc, not_deleted, update_doc_fields
from app.models.collaboration import Attachment
from app.models.decision import Decision
from app.models.identity import Role, User, UserProfile
from app.schemas.attachment import AttachmentOut
from app.services.audit_service import log_audit
from app.services.file_service import get_attachment_file_path, save_attachment
from app.services.notification_service import notify_decision_stakeholders

router = APIRouter(tags=["attachments & files"])


@router.post("/decisions/{decision_id}/attachments", response_model=AttachmentOut, status_code=status.HTTP_201_CREATED)
def upload_file_attachment(
    decision_id: UUID,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> AttachmentOut:
    """Upload a supporting file or document for a decision."""
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(decision_id)}))
    if not decision:
        raise NotFoundError(message="Decision not found.")

    att = save_attachment(db=db, decision_id=decision_id, user_id=current_user.id, file=file)
    profile = find_one_doc(db, "user_profiles", UserProfile, {"user_id": current_user.id})
    actor_name = profile.full_name if profile else current_user.email

    notify_decision_stakeholders(
        db=db,
        decision_id=decision_id,
        type="attachment_uploaded",
        title=f"New Document Attached: {att.file_name}",
        body=f"{actor_name} uploaded '{att.file_name}' to '{decision.title}'.",
        payload={"decision_id": str(decision_id), "attachment_id": str(att.id)},
        exclude_user_id=current_user.id,
    )

    return AttachmentOut(
        id=att.id,
        decision_id=att.decision_id,
        uploaded_by_id=att.uploaded_by_id,
        uploaded_by_name=actor_name,
        file_name=att.file_name,
        content_type=att.content_type,
        byte_size=att.byte_size,
        storage_backend=att.storage_backend,
        created_at=att.created_at,
    )


@router.get("/decisions/{decision_id}/attachments", response_model=list[AttachmentOut])
def list_attachments(
    decision_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> list[AttachmentOut]:
    """List all attachments uploaded to a decision."""
    attachments = find_many_docs(
        db,
        "attachments",
        Attachment,
        not_deleted({"decision_id": decision_id}),
        sort=[("created_at", DESCENDING)],
    )
    results = []
    for a in attachments:
        uploader = find_one_doc(db, "users", User, {"_id": str(a.uploaded_by_id)})
        prof = find_one_doc(db, "user_profiles", UserProfile, {"user_id": a.uploaded_by_id}) if uploader else None
        up_name = prof.full_name if prof else (uploader.email if uploader else "Unknown")
        results.append(
            AttachmentOut(
                id=a.id,
                decision_id=a.decision_id,
                uploaded_by_id=a.uploaded_by_id,
                uploaded_by_name=up_name,
                file_name=a.file_name,
                content_type=a.content_type,
                byte_size=a.byte_size,
                storage_backend=a.storage_backend,
                created_at=a.created_at,
            )
        )
    return results


@router.get("/attachments/{attachment_id}/download")
def download_attachment(
    attachment_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
):
    """Download an attachment file with authentic filename and content headers."""
    att = find_one_doc(db, "attachments", Attachment, not_deleted({"_id": str(attachment_id)}))
    if not att:
        raise NotFoundError(message="Attachment not found.")

    file_path = get_attachment_file_path(att)
    return FileResponse(
        path=str(file_path),
        filename=att.file_name,
        media_type=att.content_type,
    )


@router.delete("/attachments/{attachment_id}")
def delete_attachment(
    attachment_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> dict:
    """Soft delete an attachment."""
    att = find_one_doc(db, "attachments", Attachment, not_deleted({"_id": str(attachment_id)}))
    if not att:
        raise NotFoundError(message="Attachment not found.")

    user_role = find_one_doc(db, "roles", Role, {"_id": str(current_user.role_id)})
    is_admin = user_role and user_role.code == "administrator"
    if att.uploaded_by_id != current_user.id and not is_admin:
        raise ForbiddenError(message="You can only delete your own attachments.")

    update_doc_fields(db, "attachments", att.id, {"deleted_at": datetime.now(UTC)})
    log_audit(
        db=db,
        action="attachment_delete",
        entity_type="attachment",
        entity_id=att.id,
        actor_id=current_user.id,
        decision_id=att.decision_id,
        extra={"file_name": att.file_name},
    )
    return {"status": "ok", "message": "Attachment deleted."}
