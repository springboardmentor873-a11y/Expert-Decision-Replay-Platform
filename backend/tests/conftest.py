import os
from collections.abc import Generator

os.environ["SECRET_KEY"] = "test-secret-key-32-characters-min-for-security"
os.environ["MONGODB_URI"] = "mongodb://localhost:27017"
os.environ["MONGODB_DB_NAME"] = "edrp_test"
os.environ["ENVIRONMENT"] = "test"
os.environ["CORS_ORIGINS"] = "http://testserver"

import mongomock
import pytest
from fastapi.testclient import TestClient
from pymongo.database import Database

import app.db.health as db_health_module
import app.db.session as db_session_module
from app.core.security import create_access_token, hash_password
from app.db.base import find_one_doc, insert_doc, not_deleted
from app.db.session import ensure_indexes, get_db
from app.main import create_app
from app.models.collaboration import ApprovalStep, ApprovalWorkflow
from app.models.identity import Role, User, UserProfile
from app.models.taxonomy import DecisionCategory, DecisionTag

_mock_client = mongomock.MongoClient(tz_aware=True)
_test_db: Database = _mock_client["edrp_test"]


@pytest.fixture(scope="session", autouse=True)
def setup_test_db() -> Generator[None, None, None]:
    # Point module-level database helpers to mongomock during tests
    db_session_module.get_database = lambda: _test_db  # type: ignore[assignment]
    db_health_module.get_database = lambda: _test_db  # type: ignore[assignment]

    ensure_indexes(_test_db)

    roles_data = [
        ("employee", "Employee"),
        ("reviewer", "Reviewer"),
        ("manager", "Manager"),
        ("administrator", "Administrator"),
    ]
    for code, name in roles_data:
        if not find_one_doc(_test_db, "roles", Role, {"code": code}):
            insert_doc(
                _test_db,
                "roles",
                Role(code=code, name=name, description=f"{name} role", is_system=True),
            )

    cats = [
        ("Architecture & Engineering", "architecture-engineering"),
        ("Cloud & Infrastructure", "cloud-infrastructure"),
        ("Security & Compliance", "security-compliance"),
    ]
    for name, slug in cats:
        if not find_one_doc(_test_db, "decision_categories", DecisionCategory, {"slug": slug}):
            insert_doc(_test_db, "decision_categories", DecisionCategory(name=name, slug=slug))

    for tname in ["high-impact", "cloud", "security"]:
        if not find_one_doc(_test_db, "decision_tags", DecisionTag, {"slug": tname}):
            insert_doc(_test_db, "decision_tags", DecisionTag(name=tname, slug=tname))

    if not find_one_doc(_test_db, "approval_workflows", ApprovalWorkflow, {"is_default": True}):
        rev_role = find_one_doc(_test_db, "roles", Role, {"code": "reviewer"})
        mgr_role = find_one_doc(_test_db, "roles", Role, {"code": "manager"})
        wf = insert_doc(
            _test_db,
            "approval_workflows",
            ApprovalWorkflow(name="Default Workflow", is_default=True),
        )
        if rev_role:
            insert_doc(
                _test_db,
                "approval_steps",
                ApprovalStep(workflow_id=wf.id, step_order=1, name="Peer Review", required_role_id=rev_role.id),
            )
        if mgr_role:
            insert_doc(
                _test_db,
                "approval_steps",
                ApprovalStep(workflow_id=wf.id, step_order=2, name="Manager Sign-off", required_role_id=mgr_role.id),
            )

    yield
    _mock_client.drop_database("edrp_test")


@pytest.fixture
def db_session() -> Generator[Database, None, None]:
    yield _test_db


@pytest.fixture
def client(db_session: Database) -> Generator[TestClient, None, None]:
    application = create_app()

    def override_get_db():
        yield db_session

    application.dependency_overrides[get_db] = override_get_db
    with TestClient(application) as test_client:
        yield test_client
    application.dependency_overrides.clear()


PRE_HASHED_TEST_PASSWORD = hash_password("TestPassword123!")


def create_test_user_helper(
    db: Database,
    email: str,
    role_code: str,
    full_name: str,
) -> tuple[User, str, dict[str, str]]:
    u = find_one_doc(db, "users", User, not_deleted({"email": email}))
    if not u:
        role = find_one_doc(db, "roles", Role, {"code": role_code})
        assert role is not None
        u = insert_doc(
            db,
            "users",
            User(
                email=email,
                hashed_password=PRE_HASHED_TEST_PASSWORD,
                role_id=role.id,
                is_active=True,
            ),
        )
        insert_doc(db, "user_profiles", UserProfile(user_id=u.id, full_name=full_name))
    else:
        role = find_one_doc(db, "roles", Role, {"_id": str(u.role_id)})
        assert role is not None

    token = create_access_token(subject=u.id, extra={"role": role.code, "email": u.email})
    headers = {"Authorization": f"Bearer {token}"}
    return u, token, headers


@pytest.fixture
def employee_user(db_session: Database) -> tuple[User, str, dict[str, str]]:
    return create_test_user_helper(db_session, "test_emp@edrp.org", "employee", "Test Employee")


@pytest.fixture
def reviewer_user(db_session: Database) -> tuple[User, str, dict[str, str]]:
    return create_test_user_helper(db_session, "test_rev@edrp.org", "reviewer", "Test Reviewer")


@pytest.fixture
def manager_user(db_session: Database) -> tuple[User, str, dict[str, str]]:
    return create_test_user_helper(db_session, "test_mgr@edrp.org", "manager", "Test Manager")


@pytest.fixture
def admin_user(db_session: Database) -> tuple[User, str, dict[str, str]]:
    return create_test_user_helper(db_session, "test_admin@edrp.org", "administrator", "Test Admin")
