"""Database bootstrap and verification script for Expert Decision Replay Platform (MongoDB).

Can be run locally or against a remote MongoDB Atlas cluster by setting MONGODB_URI:
    python tools/init_db.py [--no-seed]
"""

import argparse
import logging
import sys
from pathlib import Path

backend_dir = Path(__file__).resolve().parent.parent
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

from app.core.config import settings
from app.db.health import database_is_reachable
from app.db.seed import seed_database
from app.db.session import ensure_indexes, get_database

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


def init_db(seed: bool = True) -> bool:
    logger.info("Target Environment: %s", settings.environment)
    logger.info("Target MongoDB Database: %s", settings.resolved_mongodb_db_name)
    logger.info("Checking MongoDB reachability...")

    if not database_is_reachable():
        logger.error(
            "MongoDB is unreachable. Please verify MONGODB_URI and network connectivity."
        )
        return False

    logger.info("MongoDB reachable. Creating collection indexes...")
    try:
        db = get_database()
        ensure_indexes(db)
        logger.info("Indexes created / verified successfully.")
    except Exception as e:
        logger.error("Failed to create MongoDB indexes: %s", e)
        return False

    if seed:
        logger.info("Seeding initial system roles, workflows, and demo data...")
        try:
            seed_database(db)
            logger.info("Seed data applied successfully.")
        except Exception as e:
            logger.error("Failed to seed MongoDB database: %s", e)
            return False

    logger.info("MongoDB initialization completed successfully!")
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Initialize MongoDB indexes and seed data.")
    parser.add_argument("--no-seed", action="store_true", help="Skip seeding initial demo data")
    args = parser.parse_args()

    success = init_db(seed=not args.no_seed)
    sys.exit(0 if success else 1)
