import re
from datetime import UTC, datetime
from typing import Any, TypeVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from pymongo.database import Database

T = TypeVar("T", bound="MongoDocument")


def utc_now() -> datetime:
    return datetime.now(UTC)


def ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


def to_str_id(val: UUID | str | None) -> str | None:
    if val is None:
        return None
    return str(val)


def serialize_for_mongo(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return ensure_utc(value)
    if isinstance(value, dict):
        return {k: serialize_for_mongo(v) for k, v in value.items()}
    if isinstance(value, list):
        return [serialize_for_mongo(item) for item in value]
    return value


def _normalize_doc_dates(value: Any) -> Any:
    if isinstance(value, datetime):
        return ensure_utc(value)
    if isinstance(value, dict):
        return {k: _normalize_doc_dates(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_doc_dates(item) for item in value]
    return value


class MongoDocument(BaseModel):
    """Base Pydantic document model mapped to a MongoDB collection."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: UUID = Field(default_factory=uuid4)

    def to_mongo(self) -> dict[str, Any]:
        raw = self.model_dump()
        doc_id = str(raw.pop("id"))
        doc = serialize_for_mongo(raw)
        doc["_id"] = doc_id
        return doc

    @classmethod
    def from_mongo(cls: type[T], doc: dict[str, Any] | None) -> T | None:
        if doc is None:
            return None
        data = _normalize_doc_dates(dict(doc))
        if "_id" in data:
            data["id"] = data.pop("_id")
        return cls.model_validate(data)


class TimestampDocument(MongoDocument):
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class SoftDeleteDocument(TimestampDocument):
    deleted_at: datetime | None = None


def not_deleted(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Standard MongoDB filter matching active (non-soft-deleted) records."""
    query: dict[str, Any] = {"deleted_at": None}
    if extra:
        query.update(serialize_for_mongo(extra))
    return query


def ci_exact(text: str) -> dict[str, Any]:
    """Case-insensitive exact match regex filter."""
    return {"$regex": f"^{re.escape(text.strip())}$", "$options": "i"}


def ci_contains(text: str) -> dict[str, Any]:
    """Case-insensitive substring match regex filter."""
    return {"$regex": re.escape(text.strip()), "$options": "i"}


def ci_endswith(suffix: str) -> dict[str, Any]:
    """Case-insensitive suffix match regex filter."""
    return {"$regex": f"{re.escape(suffix)}$", "$options": "i"}


def find_one_doc(
    db: Database,
    collection: str,
    model_cls: type[T],
    query: dict[str, Any],
    sort: list[tuple[str, int]] | None = None,
) -> T | None:
    clean_query = serialize_for_mongo(query)
    if sort:
        cursor = db[collection].find(clean_query).sort(sort).limit(1)
        doc = next(cursor, None)
    else:
        doc = db[collection].find_one(clean_query)
    return model_cls.from_mongo(doc)


def find_many_docs(
    db: Database,
    collection: str,
    model_cls: type[T],
    query: dict[str, Any],
    sort: list[tuple[str, int]] | None = None,
    skip: int = 0,
    limit: int = 0,
) -> list[T]:
    cursor = db[collection].find(serialize_for_mongo(query))
    if sort:
        cursor = cursor.sort(sort)
    if skip:
        cursor = cursor.skip(skip)
    if limit:
        cursor = cursor.limit(limit)
    return [item for doc in cursor if (item := model_cls.from_mongo(doc)) is not None]


def insert_doc(db: Database, collection: str, model: T) -> T:
    db[collection].insert_one(model.to_mongo())
    return model


def update_doc_fields(
    db: Database,
    collection: str,
    doc_id: UUID | str,
    updates: dict[str, Any],
    touch_updated_at: bool = True,
) -> None:
    payload = serialize_for_mongo(updates)
    if touch_updated_at and "updated_at" not in payload:
        payload["updated_at"] = utc_now()
    db[collection].update_one({"_id": str(doc_id)}, {"$set": payload})
