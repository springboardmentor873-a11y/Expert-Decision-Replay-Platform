from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import Field

from app.db.base import MongoDocument, SoftDeleteDocument, TimestampDocument, utc_now


class Decision(SoftDeleteDocument):
    owner_id: UUID
    category_id: UUID | None = None
    team_id: UUID | None = None
    approval_workflow_id: UUID | None = None
    selected_alternative_id: UUID | None = None
    title: str
    problem_statement: str
    status: str = "draft"
    implementation_status: str = "not_started"
    current_version_no: int = 0
    outcome_summary: str | None = None
    outcome_recorded_at: datetime | None = None
    outcome_recorded_by_id: UUID | None = None


class Alternative(SoftDeleteDocument):
    decision_id: UUID
    title: str
    description: str | None = None
    sort_order: int = 0
    is_selected: bool = False


class EvaluationCriterion(SoftDeleteDocument):
    decision_id: UUID
    name: str
    description: str | None = None
    weight: float = 1.0
    sort_order: int = 0


class AlternativeEvaluation(TimestampDocument):
    decision_id: UUID
    alternative_id: UUID
    criterion_id: UUID
    score: float
    notes: str | None = None
    evaluated_by_id: UUID | None = None


class Risk(SoftDeleteDocument):
    decision_id: UUID
    title: str
    description: str | None = None
    severity: str = "medium"
    likelihood: str = "medium"
    mitigation: str | None = None


class Stakeholder(SoftDeleteDocument):
    decision_id: UUID
    user_id: UUID | None = None
    display_name: str
    stakeholder_role: str | None = None


class DecisionVersion(MongoDocument):
    decision_id: UUID
    version_no: int
    reason: str
    snapshot: dict[str, Any]
    created_by_id: UUID
    created_at: datetime = Field(default_factory=utc_now)
