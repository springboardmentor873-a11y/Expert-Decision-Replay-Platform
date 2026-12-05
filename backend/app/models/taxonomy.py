from datetime import datetime
from uuid import UUID

from pydantic import Field

from app.db.base import MongoDocument, SoftDeleteDocument, utc_now


class DecisionCategory(SoftDeleteDocument):
    name: str
    slug: str
    description: str | None = None


class DecisionTag(SoftDeleteDocument):
    name: str
    slug: str


class DecisionTagLink(MongoDocument):
    decision_id: UUID
    tag_id: UUID
    created_at: datetime = Field(default_factory=utc_now)
