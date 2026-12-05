import logging
from datetime import UTC, datetime, timedelta

from pymongo.database import Database

from app.core.security import hash_password
from app.db.base import find_one_doc, insert_doc, not_deleted, update_doc_fields
from app.db.session import ensure_indexes, get_database
from app.models.collaboration import (
    Approval,
    ApprovalStep,
    ApprovalWorkflow,
    Comment,
    Discussion,
    MeetingNote,
)
from app.models.decision import (
    Alternative,
    AlternativeEvaluation,
    Decision,
    EvaluationCriterion,
    Risk,
    Stakeholder,
)
from app.models.identity import Role, Team, TeamMember, User, UserProfile
from app.models.taxonomy import DecisionCategory, DecisionTag, DecisionTagLink
from app.services.version_service import create_decision_snapshot

logger = logging.getLogger(__name__)


def seed_database(db: Database | None = None) -> None:
    """Seed MongoDB with default roles, categories, tags, workflows, demo users, and realistic decision case files."""
    target_db = db if db is not None else get_database()
    ensure_indexes(target_db)

    try:
        # 1. ROLES
        roles_data = [
            ("employee", "Employee", "Standard employee with decision creation and collaboration permissions."),
            ("reviewer", "Reviewer", "Peer/technical reviewer authorized to evaluate and verify decision cases."),
            ("manager", "Manager", "Management authority responsible for final organizational decision sign-offs."),
            ("administrator", "Administrator", "System administrator with full user management, audit, and governance controls."),
        ]
        roles_map: dict[str, Role] = {}
        for code, name, desc in roles_data:
            r = find_one_doc(target_db, "roles", Role, {"code": code})
            if not r:
                r = insert_doc(
                    target_db,
                    "roles",
                    Role(code=code, name=name, description=desc, is_system=True),
                )
            roles_map[code] = r

        # 2. DEMO USERS
        demo_users_data = [
            ("admin@edrp.org", "Password123!", "administrator", "Sarah Jenkins", "Director of IT & Enterprise Architecture", "Executive IT", "+1-555-0101"),
            ("manager@edrp.org", "Password123!", "manager", "Marcus Vance", "Engineering VP", "Engineering", "+1-555-0102"),
            ("reviewer@edrp.org", "Password123!", "reviewer", "Dr. Elena Rostova", "Principal Solutions Architect", "Architecture", "+1-555-0103"),
            ("employee@edrp.org", "Password123!", "employee", "Alex Chen", "Lead Software Engineer", "Product Engineering", "+1-555-0104"),
        ]
        users_map: dict[str, User] = {}
        for email, pwd, role_code, full_name, title, dept, phone in demo_users_data:
            u = find_one_doc(target_db, "users", User, not_deleted({"email": email}))
            if not u:
                u = insert_doc(
                    target_db,
                    "users",
                    User(
                        email=email,
                        hashed_password=hash_password(pwd),
                        role_id=roles_map[role_code].id,
                        is_active=True,
                    ),
                )
                insert_doc(
                    target_db,
                    "user_profiles",
                    UserProfile(
                        user_id=u.id,
                        full_name=full_name,
                        job_title=title,
                        department=dept,
                        phone=phone,
                    ),
                )
            users_map[email] = u

        # 3. TEAMS
        team_arch = find_one_doc(target_db, "teams", Team, not_deleted({"name": "Core Architecture Group"}))
        if not team_arch:
            team_arch = insert_doc(
                target_db,
                "teams",
                Team(
                    name="Core Architecture Group",
                    description="Cross-functional technical leadership and strategic system design.",
                    created_by_id=users_map["admin@edrp.org"].id,
                ),
            )
            for u in users_map.values():
                insert_doc(target_db, "team_members", TeamMember(team_id=team_arch.id, user_id=u.id))

        additional_teams_data = [
            ("Cloud Infrastructure & SRE", "Enterprise cloud migrations, multi-region Kubernetes clusters, and 99.99% uptime reliability engineering.", "admin@edrp.org", ["admin@edrp.org", "reviewer@edrp.org"]),
            ("Data Engineering & AI", "Large-scale data pipelines, machine learning model governance, vector search, and analytical warehouses.", "manager@edrp.org", ["manager@edrp.org", "reviewer@edrp.org"]),
            ("Cybersecurity & Zero-Trust", "Corporate identity providers, automated compliance auditing, threat modeling, and encryption standards.", "admin@edrp.org", ["admin@edrp.org", "manager@edrp.org"]),
            ("Product Innovation Lab", "Rapid prototyping, customer experience experiments, and next-generation decision automation tooling.", "manager@edrp.org", ["manager@edrp.org", "employee@edrp.org"]),
        ]

        for t_name, t_desc, creator_email, member_emails in additional_teams_data:
            existing_t = find_one_doc(target_db, "teams", Team, not_deleted({"name": t_name}))
            if not existing_t:
                new_t = insert_doc(
                    target_db,
                    "teams",
                    Team(
                        name=t_name,
                        description=t_desc,
                        created_by_id=users_map[creator_email].id,
                    ),
                )
                for m_email in member_emails:
                    if m_email in users_map:
                        insert_doc(target_db, "team_members", TeamMember(team_id=new_t.id, user_id=users_map[m_email].id))

        # 4. CATEGORIES
        cats_data = [
            ("Architecture & Engineering", "architecture-engineering", "Core software, system architecture, and tech stack choices."),
            ("Cloud & Infrastructure", "cloud-infrastructure", "Compute platforms, cloud vendors, container orchestration, and hosting."),
            ("Security & Compliance", "security-compliance", "Zero-trust models, identity management, regulatory compliance, and encryption."),
            ("Product & Strategy", "product-strategy", "Feature roadmaps, technology deprecation, and product direction."),
            ("Vendor & Tool Selection", "vendor-tool-selection", "Third-party SaaS, procurement, and commercial tool evaluation."),
            ("Operations & Governance", "operations-governance", "Standard operating procedures, change management, and team structure."),
        ]
        cats_map: dict[str, DecisionCategory] = {}
        for name, slug, desc in cats_data:
            c = find_one_doc(target_db, "decision_categories", DecisionCategory, {"slug": slug})
            if not c:
                c = insert_doc(
                    target_db,
                    "decision_categories",
                    DecisionCategory(name=name, slug=slug, description=desc),
                )
            cats_map[slug] = c

        # 5. TAGS
        tags_data = ["high-impact", "critical", "cloud", "security", "compliance", "cost-saving", "scalability", "performance"]
        tags_map: dict[str, DecisionTag] = {}
        for tname in tags_data:
            slug = tname.lower()
            t = find_one_doc(target_db, "decision_tags", DecisionTag, {"slug": slug})
            if not t:
                t = insert_doc(target_db, "decision_tags", DecisionTag(name=tname, slug=slug))
            tags_map[slug] = t

        # 6. DEFAULT APPROVAL WORKFLOW
        wf = find_one_doc(target_db, "approval_workflows", ApprovalWorkflow, not_deleted({"is_default": True}))
        if not wf:
            wf = insert_doc(
                target_db,
                "approval_workflows",
                ApprovalWorkflow(
                    name="Standard Enterprise Review & Management Approval",
                    description="Two-stage verification: Technical Peer Review followed by Executive Management Sign-off.",
                    is_default=True,
                    created_by_id=users_map["admin@edrp.org"].id,
                ),
            )
            insert_doc(
                target_db,
                "approval_steps",
                ApprovalStep(
                    workflow_id=wf.id,
                    step_order=1,
                    name="Peer & Technical Architecture Review",
                    required_role_id=roles_map["reviewer"].id,
                ),
            )
            insert_doc(
                target_db,
                "approval_steps",
                ApprovalStep(
                    workflow_id=wf.id,
                    step_order=2,
                    name="Executive Management Sign-off",
                    required_role_id=roles_map["manager"].id,
                ),
            )

        # 7. SAMPLE DECISION 1: Approved Microservices Case
        d1_title = "Transition Core Billing Engine from Monolith to Event-Driven Microservices"
        d1 = find_one_doc(target_db, "decisions", Decision, not_deleted({"title": d1_title}))
        if not d1:
            d1 = insert_doc(
                target_db,
                "decisions",
                Decision(
                    owner_id=users_map["employee@edrp.org"].id,
                    category_id=cats_map["architecture-engineering"].id,
                    team_id=team_arch.id,
                    approval_workflow_id=wf.id,
                    title=d1_title,
                    problem_statement="The existing billing subsystem inside the legacy Ruby on Rails monolith experiences severe database lock contention during end-of-month reconciliation cycles, causing peak API latencies of 4.8s and occasional payment timeout anomalies. We must decouple billing and payment settlement into an independently scalable, event-driven subsystem.",
                    status="approved",
                    implementation_status="in_progress",
                    outcome_summary="Decision fully approved and authorized for Q3 implementation. The Apache Kafka event-driven Go service approach was selected after demonstrating 10x throughput in spike benchmarks while maintaining ACID transactional guarantees via Outbox pattern.",
                    outcome_recorded_at=datetime.now(UTC) - timedelta(days=2),
                    outcome_recorded_by_id=users_map["manager@edrp.org"].id,
                ),
            )

            for slug in ["high-impact", "scalability", "performance"]:
                insert_doc(target_db, "decision_tag_links", DecisionTagLink(decision_id=d1.id, tag_id=tags_map[slug].id))

            c1 = insert_doc(target_db, "evaluation_criteria", EvaluationCriterion(decision_id=d1.id, name="Throughput & Peak Latency", weight=3.0, sort_order=1))
            c2 = insert_doc(target_db, "evaluation_criteria", EvaluationCriterion(decision_id=d1.id, name="Data Consistency & Auditability", weight=3.0, sort_order=2))
            c3 = insert_doc(target_db, "evaluation_criteria", EvaluationCriterion(decision_id=d1.id, name="Implementation Complexity & TCO", weight=2.0, sort_order=3))
            c4 = insert_doc(target_db, "evaluation_criteria", EvaluationCriterion(decision_id=d1.id, name="Developer Velocity & Tooling", weight=1.5, sort_order=4))

            a1 = insert_doc(target_db, "alternatives", Alternative(decision_id=d1.id, title="Event-Driven Microservices with Go & Apache Kafka", description="Decoupled Go microservice consuming domain events via Kafka with Postgres Outbox pattern for idempotent settlement.", sort_order=1, is_selected=True))
            a2 = insert_doc(target_db, "alternatives", Alternative(decision_id=d1.id, title="Modular Monolith Refactoring with Read Replicas", description="Extract billing domain boundary within existing codebase with dedicated Postgres read replica and Redis cache.", sort_order=2, is_selected=False))
            a3 = insert_doc(target_db, "alternatives", Alternative(decision_id=d1.id, title="Serverless AWS Lambda Pipeline with DynamoDB", description="Fully managed event pipeline using AWS EventBridge, Lambda execution workers, and DynamoDB storage.", sort_order=3, is_selected=False))

            update_doc_fields(target_db, "decisions", d1.id, {"selected_alternative_id": a1.id})

            scores_matrix = [
                (a1.id, c1.id, 95.0, "Sub-10ms response times, scales to 50k events/sec seamlessly."),
                (a1.id, c2.id, 92.0, "Outbox pattern guarantees exactly-once processing with complete ledger audit."),
                (a1.id, c3.id, 75.0, "Requires Kafka cluster operations and schema registry governance."),
                (a1.id, c4.id, 85.0, "Go tooling is mature with high test coverage and fast compile times."),
                (a2.id, c1.id, 70.0, "Addresses read locks but write contention remains bottleneck at peak periods."),
                (a2.id, c2.id, 88.0, "Strong consistency within single relational DB."),
                (a2.id, c3.id, 90.0, "Lowest upfront operational overhead."),
                (a2.id, c4.id, 80.0, "Familiar codebase for existing engineering staff."),
                (a3.id, c1.id, 88.0, "Auto-scaling is automatic though cold-starts cause occasional spikes."),
                (a3.id, c2.id, 78.0, "Eventual consistency requires custom distributed saga compensation."),
                (a3.id, c3.id, 65.0, "High monthly cost at high event volumes with vendor lock-in."),
                (a3.id, c4.id, 72.0, "Local debugging and integration testing are complex."),
            ]
            for aid, cid, sc, nt in scores_matrix:
                insert_doc(
                    target_db,
                    "alternative_evaluations",
                    AlternativeEvaluation(
                        decision_id=d1.id,
                        alternative_id=aid,
                        criterion_id=cid,
                        score=sc,
                        notes=nt,
                        evaluated_by_id=users_map["reviewer@edrp.org"].id,
                    ),
                )

            insert_doc(target_db, "risks", Risk(decision_id=d1.id, title="Distributed Transaction Failure During Payment Settlement", severity="high", likelihood="low", mitigation="Implement transactional Outbox pattern with strict idempotency keys on payment gateway calls."))
            insert_doc(target_db, "risks", Risk(decision_id=d1.id, title="Kafka Operational Complexity & Partition Lag", severity="medium", likelihood="medium", mitigation="Deploy Strimzi Kafka Operator on EKS with automated partition rebalancing and Prometheus alerts."))

            insert_doc(target_db, "stakeholders", Stakeholder(decision_id=d1.id, user_id=users_map["employee@edrp.org"].id, display_name="Alex Chen", stakeholder_role="Author & Tech Lead"))
            insert_doc(target_db, "stakeholders", Stakeholder(decision_id=d1.id, user_id=users_map["reviewer@edrp.org"].id, display_name="Dr. Elena Rostova", stakeholder_role="Principal Architect"))
            insert_doc(target_db, "stakeholders", Stakeholder(decision_id=d1.id, user_id=users_map["manager@edrp.org"].id, display_name="Marcus Vance", stakeholder_role="Executive Sponsor"))

            insert_doc(
                target_db,
                "approvals",
                Approval(
                    decision_id=d1.id,
                    step_order=1,
                    step_name="Peer & Technical Architecture Review",
                    required_role_id=roles_map["reviewer"].id,
                    actor_id=users_map["reviewer@edrp.org"].id,
                    status="approved",
                    comment="Architecture design is sound. Benchmark data verifies Go + Kafka satisfies peak throughput objectives.",
                    acted_at=datetime.now(UTC) - timedelta(days=5),
                ),
            )
            insert_doc(
                target_db,
                "approvals",
                Approval(
                    decision_id=d1.id,
                    step_order=2,
                    step_name="Executive Management Sign-off",
                    required_role_id=roles_map["manager"].id,
                    actor_id=users_map["manager@edrp.org"].id,
                    status="approved",
                    comment="Budget and headcount allocated for Q3 rollout. Proceed with phased migration.",
                    acted_at=datetime.now(UTC) - timedelta(days=2),
                ),
            )

            disc1 = insert_doc(
                target_db,
                "discussions",
                Discussion(decision_id=d1.id, title="Event Schema Registry & Backward Compatibility Strategy", created_by_id=users_map["reviewer@edrp.org"].id),
            )
            comm1 = insert_doc(
                target_db,
                "comments",
                Comment(discussion_id=disc1.id, author_id=users_map["reviewer@edrp.org"].id, body="Should we enforce Protocol Buffers or Avro with Confluent Schema Registry for all billing event schemas?"),
            )
            insert_doc(
                target_db,
                "comments",
                Comment(discussion_id=disc1.id, parent_id=comm1.id, author_id=users_map["employee@edrp.org"].id, body="We recommend Protobuf for seamless gRPC service integration and strict type generation across Go and TypeScript."),
            )

            insert_doc(
                target_db,
                "meeting_notes",
                MeetingNote(
                    decision_id=d1.id,
                    title="Architecture Review Board Sign-off Session",
                    body="ARB convened to review billing microservices decomposition. Benchmarks reviewed and verified. Approval consensus achieved.",
                    occurred_at=datetime.now(UTC) - timedelta(days=4),
                    recorded_by_id=users_map["reviewer@edrp.org"].id,
                ),
            )

            create_decision_snapshot(target_db, d1.id, users_map["admin@edrp.org"].id, reason="Final case file baseline")

        # 8. SAMPLE DECISION 2: In-Review Case
        d2_title = "Standardize on Managed Amazon EKS vs Google GKE for Multi-Region Deployments"
        d2 = find_one_doc(target_db, "decisions", Decision, not_deleted({"title": d2_title}))
        if not d2:
            d2 = insert_doc(
                target_db,
                "decisions",
                Decision(
                    owner_id=users_map["employee@edrp.org"].id,
                    category_id=cats_map["cloud-infrastructure"].id,
                    team_id=team_arch.id,
                    approval_workflow_id=wf.id,
                    title=d2_title,
                    problem_statement="Our hybrid infrastructure currently operates heterogeneous Kubernetes clusters across self-hosted hardware and multi-cloud providers. Management overhead has grown to 30% of DevOps bandwidth. We must standardize on a single primary managed container platform.",
                    status="in_review",
                    implementation_status="not_started",
                ),
            )

            insert_doc(target_db, "decision_tag_links", DecisionTagLink(decision_id=d2.id, tag_id=tags_map["cloud"].id))
            insert_doc(target_db, "decision_tag_links", DecisionTagLink(decision_id=d2.id, tag_id=tags_map["cost-saving"].id))

            insert_doc(target_db, "alternatives", Alternative(decision_id=d2.id, title="Amazon Elastic Kubernetes Service (EKS) on AWS", description="Deploy centralized clusters on AWS EKS utilizing Karpenter for node autoscaling and AWS Secrets Manager integration.", sort_order=1))
            insert_doc(target_db, "alternatives", Alternative(decision_id=d2.id, title="Google Kubernetes Engine (GKE Autopilot)", description="Utilize GKE Autopilot mode for fully automated node provisioning, patching, and multi-cluster ingress.", sort_order=2))

            insert_doc(target_db, "evaluation_criteria", EvaluationCriterion(decision_id=d2.id, name="Operational Automation & Maintenance", weight=3.0, sort_order=1))
            insert_doc(target_db, "evaluation_criteria", EvaluationCriterion(decision_id=d2.id, name="Cloud Ecosystem Integration", weight=2.5, sort_order=2))

            insert_doc(target_db, "approvals", Approval(decision_id=d2.id, step_order=1, step_name="Peer & Technical Architecture Review", required_role_id=roles_map["reviewer"].id, status="pending"))
            insert_doc(target_db, "approvals", Approval(decision_id=d2.id, step_order=2, step_name="Executive Management Sign-off", required_role_id=roles_map["manager"].id, status="waiting"))

            create_decision_snapshot(target_db, d2.id, users_map["employee@edrp.org"].id, reason="Submitted for technical review")

        # 9. SAMPLE DECISION 3: In-Approval Case
        d3_title = "Enterprise Identity Provider Migration to Okta with FIDO2 MFA"
        d3 = find_one_doc(target_db, "decisions", Decision, not_deleted({"title": d3_title}))
        if not d3:
            d3 = insert_doc(
                target_db,
                "decisions",
                Decision(
                    owner_id=users_map["employee@edrp.org"].id,
                    category_id=cats_map["security-compliance"].id,
                    team_id=team_arch.id,
                    approval_workflow_id=wf.id,
                    title=d3_title,
                    problem_statement="Legacy Active Directory federation lacks WebAuthn/FIDO2 hardware token support, failing SOC2 Type II compliance audit criteria. We require a modern cloud Identity Provider with adaptive risk policies.",
                    status="in_approval",
                    implementation_status="not_started",
                ),
            )

            insert_doc(target_db, "decision_tag_links", DecisionTagLink(decision_id=d3.id, tag_id=tags_map["security"].id))
            insert_doc(target_db, "decision_tag_links", DecisionTagLink(decision_id=d3.id, tag_id=tags_map["compliance"].id))

            alt3_1 = insert_doc(target_db, "alternatives", Alternative(decision_id=d3.id, title="Okta Workforce Identity Cloud", description="Cloud-native enterprise IdP with universal directory, adaptive MFA, and SCIM automated provisioning.", sort_order=1, is_selected=True))
            insert_doc(target_db, "alternatives", Alternative(decision_id=d3.id, title="Self-Hosted Keycloak with Hardware Security Module", description="Open-source Keycloak deployment with custom HSM integration for key protection.", sort_order=2))
            update_doc_fields(target_db, "decisions", d3.id, {"selected_alternative_id": alt3_1.id})

            insert_doc(
                target_db,
                "approvals",
                Approval(
                    decision_id=d3.id,
                    step_order=1,
                    step_name="Peer & Technical Architecture Review",
                    required_role_id=roles_map["reviewer"].id,
                    actor_id=users_map["reviewer@edrp.org"].id,
                    status="approved",
                    comment="Security review passed. Okta satisfies zero-trust architecture criteria.",
                    acted_at=datetime.now(UTC) - timedelta(days=1),
                ),
            )
            insert_doc(
                target_db,
                "approvals",
                Approval(
                    decision_id=d3.id,
                    step_order=2,
                    step_name="Executive Management Sign-off",
                    required_role_id=roles_map["manager"].id,
                    status="pending",
                ),
            )

            create_decision_snapshot(target_db, d3.id, users_map["reviewer@edrp.org"].id, reason="Review passed, awaiting management authorization")

        logger.info("Database seed completed successfully!")
    except Exception as e:
        logger.error("Error seeding MongoDB database: %s", e)
        raise


if __name__ == "__main__":
    seed_database()
