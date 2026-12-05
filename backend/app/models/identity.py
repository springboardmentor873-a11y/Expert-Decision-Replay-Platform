from datetime import datetime
from uuid import UUID

from pydantic import Field

from app.db.base import MongoDocument, SoftDeleteDocument, TimestampDocument, utc_now


class Role(TimestampDocument):
    code: str
    name: str
    description: str | None = None
    is_system: bool = True


class User(SoftDeleteDocument):
    role_id: UUID
    email: str
    hashed_password: str
    is_active: bool = True


class UserProfile(SoftDeleteDocument):
    user_id: UUID
    full_name: str
    job_title: str | None = None
    department: str | None = None
    phone: str | None = None
    avatar_storage_key: str | None = None


class Team(SoftDeleteDocument):
    name: str
    description: str | None = None
    created_by_id: UUID | None = None


class TeamMember(MongoDocument):
    team_id: UUID
    user_id: UUID
    created_at: datetime = Field(default_factory=utc_now)


class TeamJoinRequest(TimestampDocument):
    team_id: UUID
    user_id: UUID
    reason: str | None = None
    status: str = "pending"  # pending, approved, rejected
    reviewed_by_id: UUID | None = None
    reviewed_at: datetime | None = None
    response_note: str | None = None
