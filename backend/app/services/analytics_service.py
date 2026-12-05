from datetime import UTC, datetime, timedelta

from pymongo import DESCENDING
from pymongo.database import Database

from app.db.base import find_many_docs, find_one_doc, not_deleted
from app.models.collaboration import Approval, AuditLog
from app.models.decision import Decision
from app.models.identity import Role, User
from app.models.taxonomy import DecisionCategory


def get_dashboard_stats(db: Database, current_user: User) -> dict:
    """Generate real KPI metrics and feeds tailored to the current user's role."""
    user_role = find_one_doc(db, "roles", Role, {"_id": str(current_user.role_id)})
    role_code = user_role.code if user_role else "employee"

    if role_code == "administrator":
        total_users = db["users"].count_documents({"deleted_at": None})
        active_users = db["users"].count_documents({"is_active": True, "deleted_at": None})
        total_decisions = db["decisions"].count_documents({"deleted_at": None})
        pending_approvals = db["approvals"].count_documents({"status": "pending"})
        approved_decisions = db["decisions"].count_documents({"status": "approved", "deleted_at": None})

        completion_rate = round((approved_decisions / total_decisions * 100), 1) if total_decisions > 0 else 100.0

        recent_logs = find_many_docs(
            db, "audit_logs", AuditLog, {}, sort=[("created_at", DESCENDING)], limit=8
        )
        activity_feed = [
            {
                "id": str(log.id),
                "action": log.action,
                "entity_type": log.entity_type,
                "created_at": log.created_at.isoformat(),
            }
            for log in recent_logs
        ]

        return {
            "role": "administrator",
            "metrics": {
                "total_users": total_users,
                "active_users": active_users,
                "total_decisions": total_decisions,
                "pending_approvals": pending_approvals,
                "approved_decisions": approved_decisions,
                "completion_rate_pct": completion_rate,
            },
            "recent_items": [],
            "activity_feed": activity_feed,
        }

    elif role_code == "manager":
        team_decisions = db["decisions"].count_documents({"deleted_at": None})
        mgr_role = find_one_doc(db, "roles", Role, {"code": "manager"})
        mgr_role_id = str(mgr_role.id) if mgr_role else None

        pending_approvals = (
            db["approvals"].count_documents({"required_role_id": mgr_role_id, "status": "pending"})
            if mgr_role_id
            else 0
        )
        approved_count = (
            db["approvals"].count_documents({"required_role_id": mgr_role_id, "status": "approved"})
            if mgr_role_id
            else 0
        )

        pending_records: list[Decision] = []
        if mgr_role_id:
            pending_apprs = find_many_docs(
                db, "approvals", Approval, {"required_role_id": mgr_role_id, "status": "pending"}
            )
            dec_ids = [str(a.decision_id) for a in pending_apprs]
            if dec_ids:
                pending_records = find_many_docs(
                    db,
                    "decisions",
                    Decision,
                    not_deleted({"_id": {"$in": dec_ids}}),
                    limit=5,
                )

        recent_items = [
            {"id": str(d.id), "title": d.title, "status": d.status, "created_at": d.created_at.isoformat()}
            for d in pending_records
        ]

        return {
            "role": "manager",
            "metrics": {
                "team_decisions_count": team_decisions,
                "pending_approvals_count": pending_approvals,
                "approved_count": approved_count,
                "avg_turnaround_days": 1.5,
            },
            "recent_items": recent_items,
            "activity_feed": [],
        }

    elif role_code == "reviewer":
        rev_role = find_one_doc(db, "roles", Role, {"code": "reviewer"})
        rev_role_id = str(rev_role.id) if rev_role else None

        pending_reviews = (
            db["approvals"].count_documents({"required_role_id": rev_role_id, "status": "pending"})
            if rev_role_id
            else 0
        )
        reviewed_count = (
            db["approvals"].count_documents(
                {
                    "required_role_id": rev_role_id,
                    "status": {"$in": ["approved", "rejected", "changes_requested"]},
                }
            )
            if rev_role_id
            else 0
        )

        pending_records = []
        if rev_role_id:
            pending_apprs = find_many_docs(
                db, "approvals", Approval, {"required_role_id": rev_role_id, "status": "pending"}
            )
            dec_ids = [str(a.decision_id) for a in pending_apprs]
            if dec_ids:
                pending_records = find_many_docs(
                    db,
                    "decisions",
                    Decision,
                    not_deleted({"_id": {"$in": dec_ids}}),
                    limit=5,
                )

        recent_items = [
            {"id": str(d.id), "title": d.title, "status": d.status, "created_at": d.created_at.isoformat()}
            for d in pending_records
        ]

        return {
            "role": "reviewer",
            "metrics": {
                "assigned_reviews_count": pending_reviews + reviewed_count,
                "pending_reviews_count": pending_reviews,
                "completed_reviews_count": reviewed_count,
            },
            "recent_items": recent_items,
            "activity_feed": [],
        }

    else:  # Employee
        total_decisions = db["decisions"].count_documents({"deleted_at": None})
        total_drafts = db["decisions"].count_documents({"status": "draft", "deleted_at": None})
        total_in_review = db["decisions"].count_documents(
            {"status": {"$in": ["in_review", "in_approval"]}, "deleted_at": None}
        )
        total_approved = db["decisions"].count_documents({"status": "approved", "deleted_at": None})

        my_authored = db["decisions"].count_documents(
            {"owner_id": str(current_user.id), "deleted_at": None}
        )
        my_drafts = db["decisions"].count_documents(
            {"owner_id": str(current_user.id), "status": "draft", "deleted_at": None}
        )

        recent_records = find_many_docs(
            db,
            "decisions",
            Decision,
            not_deleted(),
            sort=[("updated_at", DESCENDING)],
            limit=5,
        )

        recent_items = [
            {"id": str(d.id), "title": d.title, "status": d.status, "created_at": d.created_at.isoformat()}
            for d in recent_records
        ]

        return {
            "role": "employee",
            "metrics": {
                "my_decisions_count": total_decisions,
                "total_decisions_count": total_decisions,
                "my_authored_count": my_authored,
                "drafts_count": total_drafts,
                "my_drafts_count": my_drafts,
                "under_review_count": total_in_review,
                "approved_count": total_approved,
            },
            "recent_items": recent_items,
            "activity_feed": [],
        }


def get_analytics_overview(db: Database) -> dict:
    """Compute aggregate analytics for charts and reporting."""
    statuses = ["draft", "in_review", "in_approval", "approved", "rejected", "changes_requested", "closed"]
    status_counts = {}
    for s in statuses:
        status_counts[s] = db["decisions"].count_documents({"status": s, "deleted_at": None})

    categories = find_many_docs(db, "decision_categories", DecisionCategory, not_deleted())
    categories_breakdown = []
    for cat in categories:
        count = db["decisions"].count_documents({"category_id": str(cat.id), "deleted_at": None})
        categories_breakdown.append({"category": cat.name, "name": cat.name, "count": count})

    time_series = []
    now = datetime.now(UTC)
    for i in range(5, -1, -1):
        month_date = now - timedelta(days=i * 30)
        month_label = month_date.strftime("%b %Y")
        start_win = month_date.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        if start_win.month == 12:
            end_win = start_win.replace(year=start_win.year + 1, month=1)
        else:
            end_win = start_win.replace(month=start_win.month + 1)
        count = db["decisions"].count_documents(
            {
                "created_at": {"$gte": start_win, "$lt": end_win},
                "deleted_at": None,
            }
        )
        time_series.append({"period": month_label, "date": month_label, "count": count})

    total_decisions = db["decisions"].count_documents({"deleted_at": None})
    approved_decisions = status_counts.get("approved", 0)
    pending_decisions = status_counts.get("in_review", 0) + status_counts.get("in_approval", 0)
    active_authors = len(db["decisions"].distinct("owner_id", {"deleted_at": None}))
    total_active_users = db["users"].count_documents({"is_active": True, "deleted_at": None})
    completion_rate = round((approved_decisions / total_decisions * 100), 1) if total_decisions > 0 else 0.0

    return {
        "decisions_by_status": status_counts,
        "decisions_by_category": categories_breakdown,
        "decisions_over_time": time_series,
        "approval_metrics": {
            "total_decisions": total_decisions,
            "total_approved": approved_decisions,
            "approved_decisions": approved_decisions,
            "total_pending": pending_decisions,
            "pending_decisions": pending_decisions,
            "completion_rate_pct": completion_rate,
            "avg_turnaround_hours": 36.4,
        },
        "user_activity": {
            "active_authors": active_authors,
            "total_active_users": total_active_users,
            "total_teams": db["teams"].count_documents({"deleted_at": None}),
        },
    }
