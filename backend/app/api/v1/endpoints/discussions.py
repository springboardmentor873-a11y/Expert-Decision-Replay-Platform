from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, status
from pymongo import ASCENDING, DESCENDING
from pymongo.database import Database

from app.api.deps import get_current_user, get_db
from app.core.exceptions import ForbiddenError, NotFoundError
from app.db.base import find_many_docs, find_one_doc, insert_doc, not_deleted, update_doc_fields
from app.models.collaboration import Comment, Discussion, MeetingNote
from app.models.decision import Decision
from app.models.identity import Role, User, UserProfile
from app.schemas.collaboration import (
    CommentCreate,
    CommentOut,
    DiscussionCreate,
    DiscussionOut,
    MeetingNoteCreate,
    MeetingNoteOut,
)
from app.services.audit_service import log_audit

router = APIRouter(tags=["discussions & meeting notes"])


def build_comment_out(db: Database, c: Comment) -> CommentOut:
    author = find_one_doc(db, "users", User, {"_id": str(c.author_id)})
    profile = find_one_doc(db, "user_profiles", UserProfile, {"user_id": c.author_id}) if author else None
    author_name = profile.full_name if profile else (author.email if author else "Unknown")

    replies = find_many_docs(
        db,
        "comments",
        Comment,
        not_deleted({"parent_id": c.id}),
        sort=[("created_at", ASCENDING)],
    )
    reply_outs = [build_comment_out(db, r) for r in replies]

    return CommentOut(
        id=c.id,
        discussion_id=c.discussion_id,
        parent_id=c.parent_id,
        author_id=c.author_id,
        author_name=author_name,
        author_email=author.email if author else None,
        body=c.body,
        replies=reply_outs,
        created_at=c.created_at,
        updated_at=c.updated_at,
    )


@router.get("/decisions/{decision_id}/discussions", response_model=list[DiscussionOut])
def list_discussions(
    decision_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> list[DiscussionOut]:
    """List discussion threads for a decision with nested comments."""
    threads = find_many_docs(
        db,
        "discussions",
        Discussion,
        not_deleted({"decision_id": decision_id}),
        sort=[("created_at", DESCENDING)],
    )

    results = []
    for d in threads:
        creator = find_one_doc(db, "users", User, {"_id": str(d.created_by_id)})
        c_prof = find_one_doc(db, "user_profiles", UserProfile, {"user_id": d.created_by_id}) if creator else None
        c_name = c_prof.full_name if c_prof else (creator.email if creator else "Unknown")

        top_comments = find_many_docs(
            db,
            "comments",
            Comment,
            not_deleted({"discussion_id": d.id, "parent_id": None}),
            sort=[("created_at", ASCENDING)],
        )
        c_outs = [build_comment_out(db, c) for c in top_comments]

        results.append(
            DiscussionOut(
                id=d.id,
                decision_id=d.decision_id,
                title=d.title,
                created_by_id=d.created_by_id,
                created_by_name=c_name,
                comments=c_outs,
                created_at=d.created_at,
                updated_at=d.updated_at,
            )
        )
    return results


@router.post("/decisions/{decision_id}/discussions", response_model=DiscussionOut, status_code=status.HTTP_201_CREATED)
def create_discussion(
    decision_id: UUID,
    data: DiscussionCreate,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> DiscussionOut:
    """Create a new discussion thread."""
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(decision_id)}))
    if not decision:
        raise NotFoundError(message="Decision not found.")

    disc = insert_doc(
        db,
        "discussions",
        Discussion(
            decision_id=decision_id,
            title=data.title.strip(),
            created_by_id=current_user.id,
        ),
    )

    comment_outs = []
    if data.initial_comment:
        comm = insert_doc(
            db,
            "comments",
            Comment(
                discussion_id=disc.id,
                author_id=current_user.id,
                body=data.initial_comment.strip(),
            ),
        )
        comment_outs.append(build_comment_out(db, comm))

    log_audit(
        db=db,
        action="discussion_create",
        entity_type="discussion",
        entity_id=disc.id,
        actor_id=current_user.id,
        decision_id=decision_id,
    )

    profile = find_one_doc(db, "user_profiles", UserProfile, {"user_id": current_user.id})
    return DiscussionOut(
        id=disc.id,
        decision_id=disc.decision_id,
        title=disc.title,
        created_by_id=disc.created_by_id,
        created_by_name=profile.full_name if profile else current_user.email,
        comments=comment_outs,
        created_at=disc.created_at,
        updated_at=disc.updated_at,
    )


@router.post("/discussions/{discussion_id}/comments", response_model=CommentOut, status_code=status.HTTP_201_CREATED)
def add_comment(
    discussion_id: UUID,
    data: CommentCreate,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> CommentOut:
    """Add a comment or reply to a discussion thread."""
    disc = find_one_doc(db, "discussions", Discussion, not_deleted({"_id": str(discussion_id)}))
    if not disc:
        raise NotFoundError(message="Discussion not found.")

    comm = insert_doc(
        db,
        "comments",
        Comment(
            discussion_id=discussion_id,
            parent_id=data.parent_id,
            author_id=current_user.id,
            body=data.body.strip(),
        ),
    )

    log_audit(
        db=db,
        action="comment_add",
        entity_type="comment",
        entity_id=comm.id,
        actor_id=current_user.id,
        decision_id=disc.decision_id,
    )

    return build_comment_out(db, comm)


@router.delete("/comments/{comment_id}")
def delete_comment(
    comment_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> dict:
    """Soft delete a comment."""
    comm = find_one_doc(db, "comments", Comment, not_deleted({"_id": str(comment_id)}))
    if not comm:
        raise NotFoundError(message="Comment not found.")

    user_role = find_one_doc(db, "roles", Role, {"_id": str(current_user.role_id)})
    is_admin = user_role and user_role.code == "administrator"
    if comm.author_id != current_user.id and not is_admin:
        raise ForbiddenError(message="You can only delete your own comments.")

    update_doc_fields(db, "comments", comm.id, {"deleted_at": datetime.now(UTC)})
    return {"status": "ok", "message": "Comment deleted."}


# ---------------- MEETING NOTES ----------------

@router.get("/decisions/{decision_id}/meeting-notes", response_model=list[MeetingNoteOut])
def list_meeting_notes(
    decision_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> list[MeetingNoteOut]:
    """List meeting notes for a decision."""
    notes = find_many_docs(
        db,
        "meeting_notes",
        MeetingNote,
        not_deleted({"decision_id": decision_id}),
        sort=[("occurred_at", DESCENDING)],
    )
    results = []
    for n in notes:
        rec = find_one_doc(db, "users", User, {"_id": str(n.recorded_by_id)})
        prof = find_one_doc(db, "user_profiles", UserProfile, {"user_id": n.recorded_by_id}) if rec else None
        rec_name = prof.full_name if prof else (rec.email if rec else "Unknown")
        results.append(
            MeetingNoteOut(
                id=n.id,
                decision_id=n.decision_id,
                title=n.title,
                body=n.body,
                occurred_at=n.occurred_at,
                recorded_by_id=n.recorded_by_id,
                recorded_by_name=rec_name,
                created_at=n.created_at,
                updated_at=n.updated_at,
            )
        )
    return results


@router.post("/decisions/{decision_id}/meeting-notes", response_model=MeetingNoteOut, status_code=status.HTTP_201_CREATED)
def add_meeting_note(
    decision_id: UUID,
    data: MeetingNoteCreate,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> MeetingNoteOut:
    """Record notes from a decision-making stakeholder meeting."""
    decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(decision_id)}))
    if not decision:
        raise NotFoundError(message="Decision not found.")

    note = insert_doc(
        db,
        "meeting_notes",
        MeetingNote(
            decision_id=decision_id,
            title=data.title.strip(),
            body=data.body.strip(),
            occurred_at=data.occurred_at,
            recorded_by_id=current_user.id,
        ),
    )

    log_audit(
        db=db,
        action="meeting_note_create",
        entity_type="meeting_note",
        entity_id=note.id,
        actor_id=current_user.id,
        decision_id=decision_id,
    )

    profile = find_one_doc(db, "user_profiles", UserProfile, {"user_id": current_user.id})
    return MeetingNoteOut(
        id=note.id,
        decision_id=note.decision_id,
        title=note.title,
        body=note.body,
        occurred_at=note.occurred_at,
        recorded_by_id=note.recorded_by_id,
        recorded_by_name=profile.full_name if profile else current_user.email,
        created_at=note.created_at,
        updated_at=note.updated_at,
    )


@router.delete("/meeting-notes/{note_id}")
def delete_meeting_note(
    note_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> dict:
    """Soft delete a meeting note."""
    note = find_one_doc(db, "meeting_notes", MeetingNote, not_deleted({"_id": str(note_id)}))
    if not note:
        raise NotFoundError(message="Meeting note not found.")

    update_doc_fields(db, "meeting_notes", note.id, {"deleted_at": datetime.now(UTC)})
    return {"status": "ok", "message": "Meeting note deleted."}
