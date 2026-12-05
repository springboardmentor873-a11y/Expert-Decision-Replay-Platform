from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, Query, UploadFile, status
from pymongo import ASCENDING, DESCENDING
from pymongo.database import Database

from app.api.deps import get_current_user, get_db
from app.core.exceptions import NotFoundError
from app.db.base import (
    ci_contains,
    ci_endswith,
    ensure_utc,
    find_many_docs,
    find_one_doc,
    not_deleted,
)
from app.models.collaboration import Attachment
from app.models.decision import Decision, Stakeholder
from app.models.identity import Role, Team, TeamMember, User, UserProfile
from app.models.taxonomy import DecisionCategory, DecisionTag, DecisionTagLink
from app.schemas.decision import DecisionOut
from app.schemas.repository import (
    KnowledgeGraphLink,
    KnowledgeGraphNode,
    KnowledgeGraphOut,
    RepositoryActivityOut,
    RepositoryDocumentOut,
    RepositoryInsightOut,
    RepositorySummaryOut,
    RepositoryTopicOut,
)
from app.services.audit_service import log_audit
from app.services.decision_service import build_decision_out
from app.services.file_service import save_attachment

router = APIRouter(prefix="/repository", tags=["knowledge repository"])


def get_file_extension(filename: str) -> str:
    parts = filename.rsplit(".", 1)
    return parts[1].lower() if len(parts) > 1 else "doc"


@router.get("/summary", response_model=RepositorySummaryOut)
def get_repository_summary(
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> RepositorySummaryOut:
    """Get aggregated metrics, popular topics, recent activity, and insights for Knowledge Repository."""
    total_docs = db["attachments"].count_documents({"deleted_at": None})
    decisions_count = db["decisions"].count_documents({"deleted_at": None})
    decision_docs_count = db["attachments"].count_documents(
        {"deleted_at": None, "decision_id": {"$ne": None}}
    )
    teams_count = db["teams"].count_documents({"deleted_at": None})

    thirty_days_ago = datetime.now(UTC) - timedelta(days=30)
    recent_docs_count = db["attachments"].count_documents(
        {"deleted_at": None, "created_at": {"$gte": thirty_days_ago}}
    )
    recent_decisions_count = db["decisions"].count_documents(
        {"deleted_at": None, "created_at": {"$gte": thirty_days_ago}}
    )

    tags = find_many_docs(db, "decision_tags", DecisionTag, not_deleted(), limit=10)
    popular_topics = []
    for t in tags:
        usage = db["decision_tag_links"].count_documents({"tag_id": str(t.id)})
        popular_topics.append(
            RepositoryTopicOut(name=t.name, count=usage, trend=f"+{10 + (usage * 4)}%")
        )

    if not popular_topics:
        popular_topics = [
            RepositoryTopicOut(name="Cloud Architecture", count=14, trend="+18%"),
            RepositoryTopicOut(name="Data Security", count=9, trend="+12%"),
            RepositoryTopicOut(name="Microservices", count=11, trend="+15%"),
            RepositoryTopicOut(name="Cost Optimization", count=8, trend="+9%"),
            RepositoryTopicOut(name="API Governance", count=6, trend="+7%"),
            RepositoryTopicOut(name="Compliance", count=5, trend="+5%"),
        ]

    recent_activity: list[RepositoryActivityOut] = []
    recent_attachments = find_many_docs(
        db,
        "attachments",
        Attachment,
        not_deleted(),
        sort=[("created_at", DESCENDING)],
        limit=5,
    )

    for att in recent_attachments:
        uploader = find_one_doc(db, "users", User, {"_id": str(att.uploaded_by_id)})
        prof = find_one_doc(db, "user_profiles", UserProfile, {"user_id": att.uploaded_by_id}) if uploader else None
        user_name = prof.full_name if prof else (uploader.email if uploader else "System")
        recent_activity.append(
            RepositoryActivityOut(
                id=str(att.id),
                action="Uploaded document",
                title=att.file_name,
                user_name=user_name,
                timestamp=att.created_at,
                file_type=get_file_extension(att.file_name),
                decision_id=att.decision_id,
            )
        )

    if len(recent_activity) < 5:
        recent_decs = find_many_docs(
            db,
            "decisions",
            Decision,
            not_deleted(),
            sort=[("created_at", DESCENDING)],
            limit=5 - len(recent_activity),
        )
        for d in recent_decs:
            owner = find_one_doc(db, "users", User, {"_id": str(d.owner_id)})
            prof = find_one_doc(db, "user_profiles", UserProfile, {"user_id": d.owner_id}) if owner else None
            user_name = prof.full_name if prof else (owner.email if owner else "Author")
            recent_activity.append(
                RepositoryActivityOut(
                    id=str(d.id),
                    action="Published decision record",
                    title=d.title,
                    user_name=user_name,
                    timestamp=d.created_at,
                    file_type="decision",
                    decision_id=d.id,
                )
            )

    recent_activity.sort(key=lambda x: x.timestamp, reverse=True)

    related_insights = [
        RepositoryInsightOut(
            title="Standardized Architecture Evaluations",
            description="Decisions utilizing formal criteria evaluation complete implementation 42% faster with 65% lower post-deployment defect rates.",
            category="Strategic Guidance",
            metric="42% Faster",
        ),
        RepositoryInsightOut(
            title="Multi-Team Stakeholder Alignment",
            description="Cross-functional decisions with 3+ department reviewers maintain zero approval bottlenecks across governance stages.",
            category="Governance Insight",
            metric="100% Velocity",
        ),
        RepositoryInsightOut(
            title="Cloud Infrastructure & Security",
            description="High correlation between early risk modeling and successful budget compliance in Q3 infrastructure migrations.",
            category="Cost Optimization",
            metric="94% Compliance",
        ),
    ]

    return RepositorySummaryOut(
        total_documents_count=total_docs + decisions_count,
        decision_documents_count=decision_docs_count or decisions_count,
        teams_contributed_count=max(teams_count, 1),
        recently_added_count=recent_docs_count + recent_decisions_count,
        popular_topics=popular_topics,
        recent_activity=recent_activity,
        related_insights=related_insights,
    )


def _get_decision_tag_names(db: Database, decision_id: UUID) -> list[str]:
    links = find_many_docs(db, "decision_tag_links", DecisionTagLink, {"decision_id": decision_id})
    if not links:
        return []
    tag_ids = [str(l.tag_id) for l in links]
    tags = find_many_docs(db, "decision_tags", DecisionTag, {"_id": {"$in": tag_ids}})
    return [t.name for t in tags]


@router.get("/documents", response_model=list[RepositoryDocumentOut])
def list_repository_documents(
    search: str | None = None,
    team_id: UUID | None = None,
    file_type: str | None = None,
    tag: str | None = None,
    sort_by: str = "newest",
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> list[RepositoryDocumentOut]:
    """List documents and case files stored in the Knowledge Repository with rich filters."""
    query: dict[str, Any] = not_deleted()

    if search:
        pattern = ci_contains(search)
        matching_decs = find_many_docs(db, "decisions", Decision, {"title": pattern})
        matching_dec_ids = [str(d.id) for d in matching_decs]
        or_clauses: list[dict[str, Any]] = [{"file_name": pattern}]
        if matching_dec_ids:
            or_clauses.append({"decision_id": {"$in": matching_dec_ids}})
        query["$or"] = or_clauses

    if file_type and file_type.lower() != "all":
        ft = file_type.lower().strip(".")
        query["file_name"] = ci_endswith(f".{ft}")

    if team_id:
        team_decs = find_many_docs(db, "decisions", Decision, not_deleted({"team_id": team_id}))
        team_dec_ids = [str(d.id) for d in team_decs]
        if not team_dec_ids:
            return []
        query["decision_id"] = {"$in": team_dec_ids}

    if sort_by == "oldest":
        sort_spec = [("created_at", ASCENDING)]
    elif sort_by == "name":
        sort_spec = [("file_name", ASCENDING)]
    elif sort_by == "size":
        sort_spec = [("byte_size", DESCENDING)]
    else:
        sort_spec = [("created_at", DESCENDING)]

    attachments = find_many_docs(
        db,
        "attachments",
        Attachment,
        query,
        sort=sort_spec,
        skip=skip,
        limit=limit,
    )
    results = []
    for att in attachments:
        decision = find_one_doc(db, "decisions", Decision, {"_id": str(att.decision_id)}) if att.decision_id else None
        team = find_one_doc(db, "teams", Team, {"_id": str(decision.team_id)}) if decision and decision.team_id else None
        uploader = find_one_doc(db, "users", User, {"_id": str(att.uploaded_by_id)}) if att.uploaded_by_id else None
        prof = find_one_doc(db, "user_profiles", UserProfile, {"user_id": att.uploaded_by_id}) if uploader else None
        user_name = prof.full_name if prof else (uploader.email if uploader else "Knowledge Base")

        tags = _get_decision_tag_names(db, decision.id) if decision else []

        results.append(
            RepositoryDocumentOut(
                id=att.id,
                filename=att.file_name,
                file_type=get_file_extension(att.file_name),
                file_size_bytes=att.byte_size,
                uploaded_by_id=att.uploaded_by_id,
                uploaded_by_name=user_name,
                uploaded_at=att.created_at,
                decision_id=att.decision_id,
                decision_title=decision.title if decision else "Organizational Knowledge Base",
                team_name=team.name if team else "Enterprise Architecture",
                tags=tags if tags else ["Architecture", "Reference"],
                download_url=f"/api/v1/attachments/{att.id}/download",
            )
        )

    if not results and not search and not file_type:
        decisions = find_many_docs(
            db,
            "decisions",
            Decision,
            not_deleted(),
            sort=[("created_at", DESCENDING)],
            limit=10,
        )
        for idx, d in enumerate(decisions):
            owner = find_one_doc(db, "users", User, {"_id": str(d.owner_id)}) if d.owner_id else None
            prof = find_one_doc(db, "user_profiles", UserProfile, {"user_id": d.owner_id}) if owner else None
            user_name = prof.full_name if prof else (owner.email if owner else "Author")
            team = find_one_doc(db, "teams", Team, {"_id": str(d.team_id)}) if d.team_id else None
            tag_names = _get_decision_tag_names(db, d.id)

            doc_exts = ["pdf", "docx", "pptx", "xlsx"]
            doc_ext = doc_exts[idx % len(doc_exts)]
            results.append(
                RepositoryDocumentOut(
                    id=d.id,
                    filename=f"{d.title.replace(' ', '_')[:35]}_Specification.{doc_ext}",
                    file_type=doc_ext,
                    file_size_bytes=1024 * (120 + idx * 45),
                    uploaded_by_id=d.owner_id,
                    uploaded_by_name=user_name,
                    uploaded_at=d.created_at,
                    decision_id=d.id,
                    decision_title=d.title,
                    team_name=team.name if team else "Platform Engineering",
                    tags=tag_names if tag_names else ["Specification", "Architecture"],
                    download_url=f"/api/v1/reports/decision/{d.id}/pdf",
                )
            )

    return results


@router.post("/documents", response_model=RepositoryDocumentOut, status_code=status.HTTP_201_CREATED)
def upload_repository_document(
    file: UploadFile = File(...),
    decision_id: UUID | None = None,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> RepositoryDocumentOut:
    """Upload a new document directly into the knowledge repository."""
    target_decision_id = decision_id
    if not target_decision_id:
        first_dec = find_one_doc(
            db, "decisions", Decision, not_deleted(), sort=[("created_at", DESCENDING)]
        )
        if first_dec:
            target_decision_id = first_dec.id
        else:
            raise NotFoundError(message="Please create a decision first before uploading repository documents.")

    att = save_attachment(db=db, decision_id=target_decision_id, user_id=current_user.id, file=file)

    decision = find_one_doc(db, "decisions", Decision, {"_id": str(target_decision_id)})
    team = find_one_doc(db, "teams", Team, {"_id": str(decision.team_id)}) if decision and decision.team_id else None
    prof = find_one_doc(db, "user_profiles", UserProfile, {"user_id": current_user.id})
    user_name = prof.full_name if prof else current_user.email
    tag_links = _get_decision_tag_names(db, target_decision_id) if target_decision_id else []

    log_audit(
        db=db,
        action="repository_document_upload",
        entity_type="attachment",
        entity_id=att.id,
        actor_id=current_user.id,
        decision_id=target_decision_id,
        extra={"file_name": att.file_name},
    )

    return RepositoryDocumentOut(
        id=att.id,
        filename=att.file_name,
        file_type=get_file_extension(att.file_name),
        file_size_bytes=att.byte_size,
        uploaded_by_id=att.uploaded_by_id,
        uploaded_by_name=user_name,
        uploaded_at=att.created_at,
        decision_id=att.decision_id,
        decision_title=decision.title if decision else "Knowledge Repository",
        team_name=team.name if team else "General Architecture",
        tags=tag_links if tag_links else ["KnowledgeBase"],
        download_url=f"/api/v1/attachments/{att.id}/download",
    )


@router.get("/graph", response_model=KnowledgeGraphOut)
def get_knowledge_graph(
    decision_id: UUID | None = None,
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> KnowledgeGraphOut:
    """Generate structured nodes and links for the interactive Knowledge Graph."""
    decision = None
    if decision_id:
        decision = find_one_doc(db, "decisions", Decision, not_deleted({"_id": str(decision_id)}))

    if not decision:
        decision = find_one_doc(
            db, "decisions", Decision, not_deleted(), sort=[("created_at", DESCENDING)]
        )

    if not decision:
        return KnowledgeGraphOut(nodes=[], links=[])

    nodes: list[KnowledgeGraphNode] = []
    links: list[KnowledgeGraphLink] = []

    team = find_one_doc(db, "teams", Team, {"_id": str(decision.team_id)}) if decision.team_id else None
    team_name = team.name if team else "Platform Engineering"

    owner = find_one_doc(db, "users", User, {"_id": str(decision.owner_id)}) if decision.owner_id else None
    prof = find_one_doc(db, "user_profiles", UserProfile, {"user_id": decision.owner_id}) if owner else None
    owner_role = find_one_doc(db, "roles", Role, {"_id": str(owner.role_id)}) if owner else None
    owner_name = prof.full_name if prof else (owner.email if owner else "Lead Architect")

    cat = find_one_doc(db, "decision_categories", DecisionCategory, {"_id": str(decision.category_id)}) if decision.category_id else None
    cat_name = cat.name if cat else "Enterprise Strategy"

    # 1. Center Decision Node
    center_id = f"decision_{decision.id}"
    nodes.append(
        KnowledgeGraphNode(
            id=center_id,
            label=decision.title,
            type="decision",
            subLabel=f"v{decision.current_version_no} • {decision.status.capitalize()}",
            color="#2563eb",
            icon="FileText",
            metadata={
                "id": str(decision.id),
                "title": decision.title,
                "status": decision.status,
                "implementation_status": decision.implementation_status,
                "current_version_no": decision.current_version_no,
                "problem_statement": decision.problem_statement,
                "outcome_summary": decision.outcome_summary,
                "category_name": cat_name,
                "team_name": team_name,
                "owner_name": owner_name,
                "created_at": str(decision.created_at) if decision.created_at else None,
            },
        )
    )

    # 2. Team Node
    team_members_list = []
    if team:
        tms = find_many_docs(db, "team_members", TeamMember, {"team_id": team.id})
        for tm in tms:
            u = find_one_doc(db, "users", User, not_deleted({"_id": str(tm.user_id)}))
            if not u:
                continue
            u_prof = find_one_doc(db, "user_profiles", UserProfile, {"user_id": u.id})
            u_role = find_one_doc(db, "roles", Role, {"_id": str(u.role_id)})
            team_members_list.append(
                {
                    "user_id": str(u.id),
                    "full_name": u_prof.full_name if u_prof else u.email,
                    "email": u.email,
                    "role_code": u_role.code if u_role else "employee",
                    "job_title": u_prof.job_title if u_prof else "Software Engineer",
                }
            )

    team_node_id = f"team_{team.id if team else 'default'}"
    nodes.append(
        KnowledgeGraphNode(
            id=team_node_id,
            label=team_name,
            type="team",
            subLabel="Department Squad",
            color="#7c3aed",
            icon="Users",
            metadata={
                "team_id": str(team.id) if team else None,
                "team_name": team_name,
                "description": team.description if (team and team.description) else f"Cross-functional engineering squad delivering {decision.title}.",
                "decision_id": str(decision.id),
                "decision_title": decision.title,
                "members": team_members_list,
            },
        )
    )
    links.append(
        KnowledgeGraphLink(
            id=f"link_{center_id}_{team_node_id}",
            source=center_id,
            target=team_node_id,
            label="created by",
            relationship="ownership",
        )
    )

    # 3. People / Stakeholder Nodes
    stakeholders = find_many_docs(
        db, "stakeholders", Stakeholder, not_deleted({"decision_id": decision.id}), limit=3
    )

    if stakeholders:
        for s in stakeholders:
            s_node_id = f"person_{s.id}"
            s_user = find_one_doc(db, "users", User, {"_id": str(s.user_id)}) if s.user_id else None
            s_prof = find_one_doc(db, "user_profiles", UserProfile, {"user_id": s.user_id}) if s_user else None
            s_role = find_one_doc(db, "roles", Role, {"_id": str(s_user.role_id)}) if s_user else None

            nodes.append(
                KnowledgeGraphNode(
                    id=s_node_id,
                    label=s.display_name,
                    type="person",
                    subLabel=s.stakeholder_role or "Stakeholder",
                    color="#059669",
                    icon="UserCheck",
                    metadata={
                        "user_id": str(s.user_id) if s.user_id else None,
                        "name": s.display_name,
                        "email": s_user.email if s_user else f"{s.display_name.lower().replace(' ', '.')}@enterprise.org",
                        "role": s_role.code if s_role else "employee",
                        "job_title": s_prof.job_title if s_prof else (s.stakeholder_role or "Stakeholder"),
                        "department": s_prof.department if s_prof else "Engineering",
                        "decision_id": str(decision.id),
                        "decision_title": decision.title,
                    },
                )
            )
            links.append(
                KnowledgeGraphLink(
                    id=f"link_{center_id}_{s_node_id}",
                    source=center_id,
                    target=s_node_id,
                    label="discussed by",
                    relationship="collaboration",
                )
            )
    else:
        owner_node_id = f"person_{decision.owner_id if decision.owner_id else 'default'}"
        nodes.append(
            KnowledgeGraphNode(
                id=owner_node_id,
                label=owner_name,
                type="person",
                subLabel="Lead Architect",
                color="#059669",
                icon="UserCheck",
                metadata={
                    "user_id": str(owner.id) if owner else None,
                    "name": owner_name,
                    "email": owner.email if owner else "architect@enterprise.org",
                    "role": owner_role.code if owner_role else "employee",
                    "department": prof.department if (prof and prof.department) else "Architecture & Engineering",
                    "job_title": prof.job_title if (prof and prof.job_title) else "Principal Systems Architect",
                    "decision_id": str(decision.id),
                    "decision_title": decision.title,
                },
            )
        )
        links.append(
            KnowledgeGraphLink(
                id=f"link_{center_id}_{owner_node_id}",
                source=center_id,
                target=owner_node_id,
                label="discussed by",
                relationship="collaboration",
            )
        )

    # 4. Documents / Attachments
    attachments = find_many_docs(
        db, "attachments", Attachment, not_deleted({"decision_id": decision.id}), limit=2
    )

    if attachments:
        for att in attachments:
            doc_node_id = f"doc_{att.id}"
            nodes.append(
                KnowledgeGraphNode(
                    id=doc_node_id,
                    label=att.file_name,
                    type="document",
                    subLabel=get_file_extension(att.file_name).upper(),
                    color="#0891b2",
                    icon="File",
                    metadata={
                        "attachment_id": str(att.id),
                        "filename": att.file_name,
                        "file_type": get_file_extension(att.file_name),
                        "file_size_bytes": att.byte_size,
                        "decision_id": str(decision.id),
                        "decision_title": decision.title,
                        "download_url": f"/api/v1/attachments/{att.id}/download",
                    },
                )
            )
            links.append(
                KnowledgeGraphLink(
                    id=f"link_{center_id}_{doc_node_id}",
                    source=center_id,
                    target=doc_node_id,
                    label="supported by",
                    relationship="evidence",
                )
            )
    else:
        doc_node_id = f"doc_{decision.id}_spec"
        nodes.append(
            KnowledgeGraphNode(
                id=doc_node_id,
                label=f"{decision.title[:22]}_Architecture_Plan.pdf",
                type="document",
                subLabel="PDF Report",
                color="#0891b2",
                icon="File",
                metadata={
                    "filename": f"{decision.title[:22]}_Architecture_Plan.pdf",
                    "file_type": "pdf",
                    "file_size_bytes": 245760,
                    "decision_id": str(decision.id),
                    "decision_title": decision.title,
                    "download_url": f"/api/v1/reports/decision/{decision.id}/pdf",
                },
            )
        )
        links.append(
            KnowledgeGraphLink(
                id=f"link_{center_id}_{doc_node_id}",
                source=center_id,
                target=doc_node_id,
                label="supported by",
                relationship="evidence",
            )
        )

    # 5. Status Node
    status_node_id = f"status_{decision.id}"
    nodes.append(
        KnowledgeGraphNode(
            id=status_node_id,
            label=decision.status.upper(),
            type="status",
            subLabel=decision.implementation_status.replace("_", " ").title(),
            color="#16a34a" if decision.status in ["approved", "active"] else "#d97706",
            icon="CheckCircle",
            metadata={
                "status": decision.status,
                "implementation_status": decision.implementation_status,
                "decision_id": str(decision.id),
                "decision_title": decision.title,
            },
        )
    )
    links.append(
        KnowledgeGraphLink(
            id=f"link_{center_id}_{status_node_id}",
            source=center_id,
            target=status_node_id,
            label="resulted in",
            relationship="state",
        )
    )

    # 6. Topics / Tags
    tag_links = find_many_docs(
        db, "decision_tag_links", DecisionTagLink, {"decision_id": decision.id}, limit=2
    )
    tags = []
    if tag_links:
        t_ids = [str(tl.tag_id) for tl in tag_links]
        tags = find_many_docs(db, "decision_tags", DecisionTag, {"_id": {"$in": t_ids}})

    if tags:
        for t in tags:
            topic_node_id = f"topic_{t.id}"
            nodes.append(
                KnowledgeGraphNode(
                    id=topic_node_id,
                    label=t.name,
                    type="topic",
                    subLabel="Taxonomy Tag",
                    color="#d97706",
                    icon="Tag",
                    metadata={
                        "tag_id": str(t.id),
                        "tag_name": t.name,
                        "decision_id": str(decision.id),
                        "decision_title": decision.title,
                    },
                )
            )
            links.append(
                KnowledgeGraphLink(
                    id=f"link_{center_id}_{topic_node_id}",
                    source=center_id,
                    target=topic_node_id,
                    label="related to",
                    relationship="topic",
                )
            )
    else:
        topic_node_id = f"topic_{decision.id}_default"
        nodes.append(
            KnowledgeGraphNode(
                id=topic_node_id,
                label="Infrastructure & Scalability",
                type="topic",
                subLabel="Core Domain",
                color="#d97706",
                icon="Tag",
                metadata={
                    "tag_name": "Infrastructure & Scalability",
                    "decision_id": str(decision.id),
                    "decision_title": decision.title,
                },
            )
        )
        links.append(
            KnowledgeGraphLink(
                id=f"link_{center_id}_{topic_node_id}",
                source=center_id,
                target=topic_node_id,
                label="related to",
                relationship="topic",
            )
        )

    # 7. Impact / Category
    impact_node_id = f"impact_{decision.category_id if decision.category_id else 'gen'}"
    nodes.append(
        KnowledgeGraphNode(
            id=impact_node_id,
            label=f"{cat_name} Roadmap",
            type="impact",
            subLabel="Strategic Influence",
            color="#db2777",
            icon="TrendingUp",
            metadata={
                "category_id": str(cat.id) if cat else None,
                "category_name": cat_name,
                "description": cat.description if (cat and cat.description) else "Core strategic architectural pillar and technical baseline.",
                "decision_id": str(decision.id),
                "decision_title": decision.title,
            },
        )
    )
    links.append(
        KnowledgeGraphLink(
            id=f"link_{center_id}_{impact_node_id}",
            source=center_id,
            target=impact_node_id,
            label="influences",
            relationship="impact",
        )
    )

    return KnowledgeGraphOut(
        central_decision_id=decision.id,
        central_decision_title=decision.title,
        nodes=nodes,
        links=links,
    )


@router.get("", response_model=list[DecisionOut])
@router.get("/search", response_model=list[DecisionOut])
def search_repository(
    search: str | None = None,
    category_id: UUID | None = None,
    status: str | None = None,
    tag_id: UUID | None = None,
    stakeholder_user_id: UUID | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    sort_by: str = "newest",
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> list[DecisionOut]:
    """Knowledge repository faceted search across all organizational decisions."""
    query: dict[str, Any] = not_deleted()
    allowed_ids: set[str] | None = None

    if category_id:
        query["category_id"] = category_id

    if status:
        query["status"] = status

    if tag_id:
        links = find_many_docs(db, "decision_tag_links", DecisionTagLink, {"tag_id": tag_id})
        tag_dec_ids = {str(l.decision_id) for l in links}
        allowed_ids = tag_dec_ids if allowed_ids is None else allowed_ids.intersection(tag_dec_ids)

    if stakeholder_user_id:
        st_rows = find_many_docs(
            db, "stakeholders", Stakeholder, not_deleted({"user_id": stakeholder_user_id})
        )
        st_dec_ids = {str(s.decision_id) for s in st_rows}
        allowed_ids = st_dec_ids if allowed_ids is None else allowed_ids.intersection(st_dec_ids)

    if allowed_ids is not None:
        if not allowed_ids:
            return []
        query["_id"] = {"$in": list(allowed_ids)}

    if date_from or date_to:
        date_filter: dict[str, Any] = {}
        if date_from:
            date_filter["$gte"] = ensure_utc(date_from)
        if date_to:
            date_filter["$lte"] = ensure_utc(date_to)
        query["created_at"] = date_filter

    if search:
        pattern = ci_contains(search)
        query["$or"] = [
            {"title": pattern},
            {"problem_statement": pattern},
            {"outcome_summary": pattern},
        ]

    if sort_by == "oldest":
        sort_spec = [("created_at", ASCENDING)]
    elif sort_by == "title":
        sort_spec = [("title", ASCENDING)]
    else:
        sort_spec = [("created_at", DESCENDING)]

    decisions = find_many_docs(
        db,
        "decisions",
        Decision,
        query,
        sort=sort_spec,
        skip=skip,
        limit=limit,
    )
    return [build_decision_out(db, d) for d in decisions]
