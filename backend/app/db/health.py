from pymongo.database import Database

from app.db.session import get_database


def database_is_reachable(db: Database | None = None) -> bool:
    target = db if db is not None else get_database()
    try:
        target.command("ping")
        return True
    except Exception:
        return False


def ping_session(db: Database) -> None:
    db.command("ping")
