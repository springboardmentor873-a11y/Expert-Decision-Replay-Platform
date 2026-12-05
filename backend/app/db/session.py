from collections.abc import Generator
from functools import lru_cache

from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.database import Database

from app.core.config import settings


@lru_cache
def get_mongo_client() -> MongoClient:
    """Create a cached PyMongo client configured for local or MongoDB Atlas deployments."""
    return MongoClient(
        settings.mongodb_uri,
        tz_aware=True,
        serverSelectionTimeoutMS=5000,
        connectTimeoutMS=5000,
    )


def get_database() -> Database:
    """Return the configured MongoDB database instance."""
    client = get_mongo_client()
    return client[settings.resolved_mongodb_db_name]


def get_db() -> Generator[Database, None, None]:
    """FastAPI dependency yielding the active MongoDB Database handle."""
    yield get_database()


def ensure_indexes(db: Database) -> None:
    """Create required MongoDB indexes idempotently."""
    db["roles"].create_index([("code", ASCENDING)], unique=True)
    db["users"].create_index([("email", ASCENDING), ("deleted_at", ASCENDING)])
    db["user_profiles"].create_index([("user_id", ASCENDING)], unique=True)
    db["teams"].create_index([("name", ASCENDING), ("deleted_at", ASCENDING)])
    db["team_members"].create_index([("team_id", ASCENDING), ("user_id", ASCENDING)], unique=True)
    db["team_join_requests"].create_index([("team_id", ASCENDING), ("user_id", ASCENDING), ("status", ASCENDING)])

    db["decision_categories"].create_index([("slug", ASCENDING)], unique=True)
    db["decision_tags"].create_index([("slug", ASCENDING)], unique=True)
    db["decision_tag_links"].create_index([("decision_id", ASCENDING), ("tag_id", ASCENDING)], unique=True)

    db["decisions"].create_index([("deleted_at", ASCENDING), ("created_at", DESCENDING)])
    db["decisions"].create_index([("owner_id", ASCENDING), ("deleted_at", ASCENDING)])
    db["decisions"].create_index([("status", ASCENDING), ("deleted_at", ASCENDING)])
    db["decisions"].create_index([("category_id", ASCENDING), ("deleted_at", ASCENDING)])
    db["decisions"].create_index([("team_id", ASCENDING), ("deleted_at", ASCENDING)])

    db["alternatives"].create_index([("decision_id", ASCENDING), ("deleted_at", ASCENDING), ("sort_order", ASCENDING)])
    db["evaluation_criteria"].create_index([("decision_id", ASCENDING), ("deleted_at", ASCENDING), ("sort_order", ASCENDING)])
    db["alternative_evaluations"].create_index([("alternative_id", ASCENDING), ("criterion_id", ASCENDING)], unique=True)
    db["alternative_evaluations"].create_index([("decision_id", ASCENDING)])

    db["risks"].create_index([("decision_id", ASCENDING), ("deleted_at", ASCENDING)])
    db["stakeholders"].create_index([("decision_id", ASCENDING), ("deleted_at", ASCENDING)])
    db["decision_versions"].create_index([("decision_id", ASCENDING), ("version_no", ASCENDING)], unique=True)

    db["discussions"].create_index([("decision_id", ASCENDING), ("deleted_at", ASCENDING)])
    db["comments"].create_index([("discussion_id", ASCENDING), ("parent_id", ASCENDING), ("deleted_at", ASCENDING)])
    db["meeting_notes"].create_index([("decision_id", ASCENDING), ("deleted_at", ASCENDING)])

    db["approval_workflows"].create_index([("is_default", ASCENDING), ("deleted_at", ASCENDING)])
    db["approval_steps"].create_index([("workflow_id", ASCENDING), ("step_order", ASCENDING)], unique=True)
    db["approvals"].create_index([("decision_id", ASCENDING), ("step_order", ASCENDING)])
    db["approvals"].create_index([("decision_id", ASCENDING), ("status", ASCENDING)])

    db["notifications"].create_index([("user_id", ASCENDING), ("deleted_at", ASCENDING), ("read_at", ASCENDING), ("created_at", DESCENDING)])
    db["attachments"].create_index([("decision_id", ASCENDING), ("deleted_at", ASCENDING)])
    db["audit_logs"].create_index([("created_at", DESCENDING), ("actor_id", ASCENDING), ("decision_id", ASCENDING)])
