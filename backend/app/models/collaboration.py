from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import Field

from app.db.base import MongoDocument, SoftDeleteDocument, TimestampDocument, utc_now


class Discussion(SoftDeleteDocument):
    decision_id: UUID
    title: str
    created_by_id: UUID


class Comment(SoftDeleteDocument):
    discussion_id: UUID
    parent_id: UUID | None = None
    author_id: UUID
    body: str


class MeetingNote(SoftDeleteDocument):
    decision_id: UUID
    title: str
    body: str
    occurred_at: datetime
    recorded_by_id: UUID


class ApprovalWorkflow(SoftDeleteDocument):
    name: str
    description: str | None = None
    is_default: bool = False
    created_by_id: UUID | None = None


class ApprovalStep(TimestampDocument):
    workflow_id: UUID
    step_order: int
    name: str
    required_role_id: UUID


class Approval(TimestampDocument):
    decision_id: UUID
    approval_step_id: UUID | None = None
    step_order: int
    step_name: str
    required_role_id: UUID
    assignee_id: UUID | None = None
    actor_id: UUID | None = None
    status: str = "pending"
    comment: str | None = None
    acted_at: datetime | None = None


class Notification(MongoDocument):
    user_id: UUID
    decision_id: UUID | None = None
    type: str
    title: str
    body: str | None = None
    payload: dict[str, Any] | None = None
    read_at: datetime | None = None
    created_at: datetime = Field(default_factory=utc_now)
    deleted_at: datetime | None = None


class Attachment(SoftDeleteDocument):
    decision_id: UUID
    uploaded_by_id: UUID
    file_name: str
    content_type: str
    byte_size: int
    storage_backend: str = "local"
    storage_key: str


class AuditLog(MongoDocument):
    actor_id: UUID | None = None
    action: str
    entity_type: str
    entity_id: UUID
    decision_id: UUID | None = None
    ip_address: str | None = None
    user_agent: str | None = None
    extra: dict[str, Any] | None = None
    created_at: datetime = Field(default_factory=utc_now)
