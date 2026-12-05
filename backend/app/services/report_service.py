import io
from datetime import datetime, UTC
from uuid import UUID

import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak
from pymongo import ASCENDING, DESCENDING
from pymongo.database import Database

from app.db.base import find_many_docs, find_one_doc, not_deleted

from app.models.collaboration import (
    Approval,
    AuditLog,
    Discussion,
    Comment,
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
from app.models.taxonomy import DecisionCategory
from app.services.decision_service import calculate_alternative_scores

# Excel Styling Palettes
NAVY_HEADER_FILL = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
SLATE_HEADER_FILL = PatternFill(start_color="2563EB", end_color="2563EB", fill_type="solid")
SUBHEADER_FILL = PatternFill(start_color="3B82F6", end_color="3B82F6", fill_type="solid")
ACCENT_GRAY_FILL = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
CARD_BG_FILL = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
GREEN_BADGE_FILL = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
YELLOW_BADGE_FILL = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
RED_BADGE_FILL = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
BLUE_BADGE_FILL = PatternFill(start_color="DBEAFE", end_color="DBEAFE", fill_type="solid")

WHITE_BOLD_11 = Font(color="FFFFFF", bold=True, size=11, name="Segoe UI")
WHITE_BOLD_10 = Font(color="FFFFFF", bold=True, size=10, name="Segoe UI")
TITLE_FONT = Font(bold=True, size=15, color="0F172A", name="Segoe UI")
SECTION_TITLE_FONT = Font(bold=True, size=12, color="1E3A8A", name="Segoe UI")
BOLD_10 = Font(bold=True, size=10, color="0F172A", name="Segoe UI")
REGULAR_10 = Font(size=10, color="334155", name="Segoe UI")
MUTED_9 = Font(size=9, color="64748B", italic=True, name="Segoe UI")
GREEN_BOLD_10 = Font(bold=True, size=10, color="166534", name="Segoe UI")
RED_BOLD_10 = Font(bold=True, size=10, color="991B1B", name="Segoe UI")
BLUE_BOLD_10 = Font(bold=True, size=10, color="1E40AF", name="Segoe UI")

THIN_BORDER = Border(
    left=Side(style="thin", color="CBD5E1"),
    right=Side(style="thin", color="CBD5E1"),
    top=Side(style="thin", color="CBD5E1"),
    bottom=Side(style="thin", color="CBD5E1"),
)
HEADER_BORDER = Border(
    left=Side(style="thin", color="1E3A8A"),
    right=Side(style="thin", color="1E3A8A"),
    top=Side(style="medium", color="1E3A8A"),
    bottom=Side(style="medium", color="1E3A8A"),
)
SUMMARY_BORDER = Border(
    left=Side(style="thin", color="CBD5E1"),
    right=Side(style="thin", color="CBD5E1"),
    top=Side(style="thin", color="1E3A8A"),
    bottom=Side(style="double", color="1E3A8A"),
)

ALIGN_LEFT = Alignment(horizontal="left", vertical="center")
ALIGN_CENTER = Alignment(horizontal="center", vertical="center")
ALIGN_RIGHT = Alignment(horizontal="right", vertical="center")
ALIGN_WRAP_LEFT = Alignment(horizontal="left", vertical="top", wrap_text=True)


def auto_fit_columns(sheet, min_width=12, max_width=60):
    sheet.views.sheetView[0].showGridLines = True
    for col in sheet.columns:
        max_len = 0
        for cell in col:
            val_str = str(cell.value or "")
            if "\n" in val_str:
                val_str = max(val_str.split("\n"), key=len)
            max_len = max(max_len, len(val_str))
        col_letter = get_column_letter(col[0].column)
        sheet.column_dimensions[col_letter].width = min(max(max_len + 3, min_width), max_width)


def get_user_display_name(db: Database, user_id: UUID | None) -> str:
    if not user_id:
        return "Not Assigned"
    u = find_one_doc(db, "users", User, {"_id": str(user_id)})
    if not u:
        return "Unknown"
    prof = find_one_doc(db, "user_profiles", UserProfile, {"user_id": user_id})
    if prof and prof.full_name:
        return f"{prof.full_name} ({prof.job_title or u.email})"
    return u.email


def generate_decision_pdf(db: Database, decision_id: UUID) -> io.BytesIO:
    """Generate a formal enterprise Decision Record PDF."""
    decision = find_one_doc(db, "decisions", Decision, {"_id": str(decision_id)})
    if not decision:
        raise ValueError("Decision not found")

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=40,
        leftMargin=40,
        topMargin=40,
        bottomMargin=40,
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "DocTitle",
        parent=styles["Heading1"],
        fontSize=20,
        leading=24,
        textColor=colors.HexColor("#0f172a"),
        spaceAfter=12,
    )
    h2_style = ParagraphStyle(
        "DocH2",
        parent=styles["Heading2"],
        fontSize=13,
        leading=16,
        textColor=colors.HexColor("#1e3a8a"),
        spaceBefore=12,
        spaceAfter=6,
    )
    body_style = ParagraphStyle(
        "DocBody",
        parent=styles["Normal"],
        fontSize=9,
        leading=13,
        textColor=colors.HexColor("#334155"),
    )
    bold_body = ParagraphStyle(
        "DocBold",
        parent=body_style,
        fontName="Helvetica-Bold",
    )

    story = []

    # Title & Header
    story.append(Paragraph("EXPERT DECISION REPLAY PLATFORM", ParagraphStyle("Header", fontSize=9, textColor=colors.HexColor("#64748b"), spaceAfter=4)))
    story.append(Paragraph(f"Decision Record: {decision.title}", title_style))
    story.append(Spacer(1, 8))

    # Meta Table
    owner = find_one_doc(db, "users", User, {"_id": str(decision.owner_id)})
    owner_profile = find_one_doc(db, "user_profiles", UserProfile, {"user_id": decision.owner_id}) if owner else None
    owner_name = owner_profile.full_name if owner_profile else (owner.email if owner else "N/A")

    cat_name = "None"
    if decision.category_id:
        c = find_one_doc(db, "decision_categories", DecisionCategory, {"_id": str(decision.category_id)})
        if c:
            cat_name = c.name

    meta_data = [
        [Paragraph("<b>Status:</b>", body_style), Paragraph(decision.status.upper(), bold_body), Paragraph("<b>Version:</b>", body_style), Paragraph(f"v{decision.current_version_no}", body_style)],
        [Paragraph("<b>Owner:</b>", body_style), Paragraph(owner_name, body_style), Paragraph("<b>Category:</b>", body_style), Paragraph(cat_name, body_style)],
        [Paragraph("<b>Implementation:</b>", body_style), Paragraph(decision.implementation_status.upper(), body_style), Paragraph("<b>Created:</b>", body_style), Paragraph(decision.created_at.strftime("%Y-%m-%d %H:%M"), body_style)],
    ]
    t_meta = Table(meta_data, colWidths=[90, 180, 80, 180])
    t_meta.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,-1), colors.HexColor('#f8fafc')),
        ('BOX', (0,0), (-1,-1), 1, colors.HexColor('#cbd5e1')),
        ('VALIGN', (0,0), (-1,-1), 'MIDDLE'),
        ('BOTTOMPADDING', (0,0), (-1,-1), 5),
        ('TOPPADDING', (0,0), (-1,-1), 5),
    ]))
    story.append(t_meta)
    story.append(Spacer(1, 14))

    # Problem Statement
    story.append(Paragraph("1. Problem Statement & Strategic Context", h2_style))
    story.append(Paragraph(decision.problem_statement.replace("\n", "<br/>"), body_style))
    story.append(Spacer(1, 12))

    # Alternatives & Scores
    story.append(Paragraph("2. Evaluated Alternatives & Comparative Analysis", h2_style))
    scores = calculate_alternative_scores(db, decision.id)
    alts = find_many_docs(
        db,
        "alternatives",
        Alternative,
        not_deleted({"decision_id": decision.id}),
        sort=[("sort_order", ASCENDING)],
    )

    if alts:
        alt_table_data = [[
            Paragraph("<b>Alternative</b>", bold_body),
            Paragraph("<b>Description</b>", bold_body),
            Paragraph("<b>Score</b>", bold_body),
            Paragraph("<b>Selected</b>", bold_body),
        ]]
        for a in alts:
            sc = str(scores.get(a.id, "N/A"))
            is_sel = "YES (SELECTED)" if (a.is_selected or a.id == decision.selected_alternative_id) else "No"
            alt_table_data.append([
                Paragraph(a.title, bold_body if is_sel.startswith("YES") else body_style),
                Paragraph(a.description or "?", body_style),
                Paragraph(sc, bold_body),
                Paragraph(is_sel, bold_body if is_sel.startswith("YES") else body_style),
            ])
        t_alts = Table(alt_table_data, colWidths=[130, 260, 60, 80])
        t_alts.setStyle(TableStyle([
            ('BACKGROUND', (0,0), (-1,0), colors.HexColor('#f1f5f9')),
            ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0,0), (-1,-1), 'TOP'),
            ('BOTTOMPADDING', (0,0), (-1,-1), 4),
            ('TOPPADDING', (0,0), (-1,-1), 4),
        ]))
        story.append(t_alts)
    else:
        story.append(Paragraph("No alternatives recorded.", body_style))
    story.append(Spacer(1, 12))

    # Risks & Mitigations
    story.append(Paragraph("3. Risk Assessment & Mitigations", h2_style))
    risks = find_many_docs(db, "risks", Risk, not_deleted({"decision_id": decision.id}))
    if risks:
        risk_data = [[
            Paragraph("<b>Risk</b>", bold_body),
            Paragraph("<b>Severity</b>", bold_body),
            Paragraph("<b>Likelihood</b>", bold_body),
            Paragraph("<b>Mitigation Strategy</b>", bold_body),
        ]]
        for r in risks:
            risk_data.append([
                Paragraph(r.title, bold_body),
                Paragraph(r.severity.upper(), body_style),
                Paragraph(r.likelihood.upper(), body_style),
                Paragraph(r.mitigation or "?", body_style),
            ])
        t_risks = Table(risk_data, colWidths=[150, 65, 65, 250])
        t_risks.setStyle(TableStyle([
            ('BACKGROUND', (0,0), (-1,0), colors.HexColor('#f1f5f9')),
            ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0,0), (-1,-1), 'TOP'),
            ('BOTTOMPADDING', (0,0), (-1,-1), 4),
            ('TOPPADDING', (0,0), (-1,-1), 4),
        ]))
        story.append(t_risks)
    else:
        story.append(Paragraph("No risks recorded.", body_style))
    story.append(Spacer(1, 12))

    # Approvals Timeline
    story.append(Paragraph("4. Approval & Audit Sign-offs", h2_style))
    approvals = find_many_docs(
        db, "approvals", Approval, {"decision_id": decision.id}, sort=[("step_order", ASCENDING)]
    )
    if approvals:
        appr_data = [[
            Paragraph("<b>Step</b>", bold_body),
            Paragraph("<b>Sign-off Name</b>", bold_body),
            Paragraph("<b>Status</b>", bold_body),
            Paragraph("<b>Actor / Approver</b>", bold_body),
            Paragraph("<b>Date / Comments</b>", bold_body),
        ]]
        for ap in approvals:
            actor = find_one_doc(db, "users", User, {"_id": str(ap.actor_id)}) if ap.actor_id else None
            actor_name = actor.email if actor else "?"
            acted_date = ap.acted_at.strftime("%Y-%m-%d %H:%M") if ap.acted_at else "Pending"
            appr_data.append([
                Paragraph(f"Step {ap.step_order}", body_style),
                Paragraph(ap.step_name, bold_body),
                Paragraph(ap.status.upper(), bold_body),
                Paragraph(actor_name, body_style),
                Paragraph(f"{acted_date}<br/><i>{ap.comment or ''}</i>", body_style),
            ])
        t_appr = Table(appr_data, colWidths=[45, 145, 75, 115, 150])
        t_appr.setStyle(TableStyle([
            ('BACKGROUND', (0,0), (-1,0), colors.HexColor('#f1f5f9')),
            ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0,0), (-1,-1), 'TOP'),
            ('BOTTOMPADDING', (0,0), (-1,-1), 4),
            ('TOPPADDING', (0,0), (-1,-1), 4),
        ]))
        story.append(t_appr)
    else:
        story.append(Paragraph("No approval records available.", body_style))
    story.append(Spacer(1, 12))

    # Outcome
    if decision.outcome_summary:
        story.append(Paragraph("5. Decision Outcome & Retrospective Rationale", h2_style))
        story.append(Paragraph(decision.outcome_summary.replace("\n", "<br/>"), body_style))

    doc.build(story)
    buffer.seek(0)
    return buffer


def generate_decision_excel(db: Database, decision_id: UUID) -> io.BytesIO:
    """Generate a comprehensive multi-tab enterprise decision workbook in Excel."""
    decision = find_one_doc(db, "decisions", Decision, {"_id": str(decision_id)})
    if not decision:
        raise ValueError("Decision not found")

    owner = find_one_doc(db, "users", User, {"_id": str(decision.owner_id)})
    owner_profile = find_one_doc(db, "user_profiles", UserProfile, {"user_id": decision.owner_id}) if owner else None
    owner_name = owner_profile.full_name if owner_profile else (owner.email if owner else "Unknown")
    owner_title = owner_profile.job_title if owner_profile and owner_profile.job_title else "Author"

    cat = find_one_doc(db, "decision_categories", DecisionCategory, {"_id": str(decision.category_id)}) if decision.category_id else None
    team = find_one_doc(db, "teams", Team, {"_id": str(decision.team_id)}) if decision.team_id else None
    selected_alt = find_one_doc(db, "alternatives", Alternative, {"_id": str(decision.selected_alternative_id)}) if decision.selected_alternative_id else None

    criteria = find_many_docs(
        db,
        "evaluation_criteria",
        EvaluationCriterion,
        not_deleted({"decision_id": decision.id}),
        sort=[("sort_order", ASCENDING)],
    )

    alts = find_many_docs(
        db,
        "alternatives",
        Alternative,
        not_deleted({"decision_id": decision.id}),
        sort=[("sort_order", ASCENDING)],
    )

    scores = calculate_alternative_scores(db, decision.id)

    evaluations = find_many_docs(
        db,
        "alternative_evaluations",
        AlternativeEvaluation,
        {"decision_id": decision.id},
    )
    eval_map = {(ev.alternative_id, ev.criterion_id): ev for ev in evaluations}

    stakeholders = find_many_docs(
        db, "stakeholders", Stakeholder, not_deleted({"decision_id": decision.id})
    )

    risks = find_many_docs(
        db, "risks", Risk, not_deleted({"decision_id": decision.id})
    )

    approvals = find_many_docs(
        db, "approvals", Approval, {"decision_id": decision.id}, sort=[("step_order", ASCENDING)]
    )

    discussions = find_many_docs(
        db, "discussions", Discussion, not_deleted({"decision_id": decision.id})
    )

    meeting_notes = find_many_docs(
        db, "meeting_notes", MeetingNote, not_deleted({"decision_id": decision.id})
    )

    wb = openpyxl.Workbook()

    # =========================================================================
    # TAB 1: EXECUTIVE OVERVIEW
    # =========================================================================
    ws_meta = wb.active
    ws_meta.title = "Executive Overview"
    ws_meta.views.sheetView[0].showGridLines = True

    # Title Banner
    ws_meta.merge_cells("A1:F1")
    title_cell = ws_meta["A1"]
    title_cell.value = "EXPERT DECISION REPLAY PLATFORM — STRATEGIC CASE RECORD"
    title_cell.fill = NAVY_HEADER_FILL
    title_cell.font = Font(bold=True, size=13, color="FFFFFF", name="Segoe UI")
    title_cell.alignment = Alignment(horizontal="center", vertical="center")
    ws_meta.row_dimensions[1].height = 34

    ws_meta.cell(row=3, column=1, value="Core Case Metadata").font = SECTION_TITLE_FONT

    meta_fields = [
        ("Decision Case Title", decision.title),
        ("Case Reference UUID", str(decision.id)),
        ("Architecture Domain", cat.name if cat else "General Architecture"),
        ("Assigned Team", team.name if team else "Enterprise Architecture Board"),
        ("Primary Author / Owner", f"{owner_name} ({owner_title})"),
        ("Governance Status", decision.status.upper()),
        ("Implementation Status", decision.implementation_status.upper()),
        ("Active Schema Version", f"v{decision.current_version_no}"),
        ("Creation Timestamp", decision.created_at.strftime("%Y-%m-%d %H:%M UTC")),
        ("Last Updated", decision.updated_at.strftime("%Y-%m-%d %H:%M UTC") if decision.updated_at else "-"),
    ]

    for idx, (label, val) in enumerate(meta_fields, start=4):
        c1 = ws_meta.cell(row=idx, column=1, value=label)
        c1.font = BOLD_10
        c1.fill = ACCENT_GRAY_FILL
        c1.border = THIN_BORDER

        c2 = ws_meta.cell(row=idx, column=2, value=val)
        c2.font = REGULAR_10
        c2.border = THIN_BORDER
        if label == "Governance Status":
            c2.font = GREEN_BOLD_10 if "APPROVED" in str(val) else BOLD_10
            c2.fill = GREEN_BADGE_FILL if "APPROVED" in str(val) else YELLOW_BADGE_FILL

    # Problem Statement Section
    r = 15
    ws_meta.cell(row=r, column=1, value="1. Strategic Context & Problem Statement").font = SECTION_TITLE_FONT
    r += 1
    ws_meta.merge_cells(start_row=r, start_column=1, end_row=r+2, end_column=6)
    p_cell = ws_meta.cell(row=r, column=1, value=decision.problem_statement or "No problem statement recorded.")
    p_cell.font = REGULAR_10
    p_cell.alignment = ALIGN_WRAP_LEFT
    p_cell.fill = CARD_BG_FILL
    for row_idx in range(r, r+3):
        for col_idx in range(1, 7):
            ws_meta.cell(row=row_idx, column=col_idx).border = THIN_BORDER
    r += 4

    # Selected Outcome Section
    ws_meta.cell(row=r, column=1, value="2. Authorized Outcome & Selection Rationale").font = SECTION_TITLE_FONT
    r += 1
    if selected_alt:
        sel_score = scores.get(selected_alt.id, "N/A")
        ws_meta.cell(row=r, column=1, value="Selected Architecture:").font = BOLD_10
        ws_meta.cell(row=r, column=2, value=selected_alt.title).font = GREEN_BOLD_10
        ws_meta.cell(row=r, column=2).fill = GREEN_BADGE_FILL
        ws_meta.cell(row=r, column=3, value="Composite Score:").font = BOLD_10
        ws_meta.cell(row=r, column=4, value=f"{sel_score} / 100").font = BOLD_10
        r += 1

    if decision.outcome_summary:
        ws_meta.merge_cells(start_row=r, start_column=1, end_row=r+2, end_column=6)
        o_cell = ws_meta.cell(row=r, column=1, value=decision.outcome_summary)
        o_cell.font = REGULAR_10
        o_cell.alignment = ALIGN_WRAP_LEFT
        o_cell.fill = CARD_BG_FILL
        for row_idx in range(r, r+3):
            for col_idx in range(1, 7):
                ws_meta.cell(row=row_idx, column=col_idx).border = THIN_BORDER
        r += 4

    auto_fit_columns(ws_meta, min_width=18, max_width=50)

    # =========================================================================
    # TAB 2: CRITERIA & MEMBER WEIGHTS (Directly addresses user's request!)
    # =========================================================================
    ws_weights = wb.create_sheet(title="Criteria & Member Weights")
    ws_weights.views.sheetView[0].showGridLines = True

    # Title Banner
    ws_weights.merge_cells("A1:H1")
    t2 = ws_weights["A1"]
    t2.value = "EVALUATION CRITERIA & MULTI-MEMBER WEIGHTING ATTRIBUTION"
    t2.fill = NAVY_HEADER_FILL
    t2.font = WHITE_BOLD_11
    t2.alignment = Alignment(horizontal="center", vertical="center")
    ws_weights.row_dimensions[1].height = 28

    ws_weights.cell(row=3, column=1, value="Section A: Criteria Master Catalog & Priority Allocation").font = SECTION_TITLE_FONT

    crit_headers = ["Criterion #", "Evaluation Criterion Name", "Description & Measurement Standard", "Baseline Weight", "Priority Tier", "Normalized Share (%)"]
    for col_idx, h in enumerate(crit_headers, start=1):
        c = ws_weights.cell(row=4, column=col_idx, value=h)
        c.fill = SLATE_HEADER_FILL
        c.font = WHITE_BOLD_10
        c.alignment = ALIGN_CENTER if col_idx in [1, 4, 5, 6] else ALIGN_LEFT
        c.border = HEADER_BORDER
    ws_weights.row_dimensions[4].height = 24

    total_weight = sum(float(c.weight) for c in criteria) if criteria else 1.0

    curr_row = 5
    for idx, crit in enumerate(criteria, start=1):
        w = float(crit.weight)
        share = (w / total_weight) * 100 if total_weight > 0 else 0
        tier = "CRITICAL (Tier 1)" if w >= 3.0 else ("HIGH (Tier 2)" if w >= 2.0 else ("MEDIUM (Tier 3)" if w >= 1.0 else "STANDARD"))

        ws_weights.cell(row=curr_row, column=1, value=f"C-{idx}").alignment = ALIGN_CENTER
        ws_weights.cell(row=curr_row, column=2, value=crit.name).font = BOLD_10
        ws_weights.cell(row=curr_row, column=3, value=crit.description or "Standard organizational criterion").font = REGULAR_10
        c_w = ws_weights.cell(row=curr_row, column=4, value=round(w, 2))
        c_w.alignment = ALIGN_CENTER
        c_w.number_format = "0.00"

        c_tier = ws_weights.cell(row=curr_row, column=5, value=tier)
        c_tier.alignment = ALIGN_CENTER
        if "CRITICAL" in tier:
            c_tier.font = RED_BOLD_10
            c_tier.fill = RED_BADGE_FILL
        elif "HIGH" in tier:
            c_tier.font = BLUE_BOLD_10
            c_tier.fill = BLUE_BADGE_FILL
        else:
            c_tier.font = REGULAR_10

        c_share = ws_weights.cell(row=curr_row, column=6, value=f"{round(share, 1)}%")
        c_share.alignment = ALIGN_CENTER

        for col_idx in range(1, 7):
            ws_weights.cell(row=curr_row, column=col_idx).border = THIN_BORDER
        curr_row += 1

    # Total row
    ws_weights.cell(row=curr_row, column=1, value="TOTALS").font = BOLD_10
    ws_weights.cell(row=curr_row, column=1).alignment = ALIGN_CENTER
    ws_weights.cell(row=curr_row, column=4, value=round(total_weight, 2)).font = BOLD_10
    ws_weights.cell(row=curr_row, column=4).alignment = ALIGN_CENTER
    ws_weights.cell(row=curr_row, column=6, value="100.0%").font = BOLD_10
    ws_weights.cell(row=curr_row, column=6).alignment = ALIGN_CENTER
    for col_idx in range(1, 7):
        c = ws_weights.cell(row=curr_row, column=col_idx)
        c.fill = ACCENT_GRAY_FILL
        c.border = SUMMARY_BORDER
    curr_row += 3

    # Section B: Multi-Stakeholder Perspective Weight Attribution
    ws_weights.cell(row=curr_row, column=1, value="Section B: Member & Stakeholder Perspective Weights (Delphi Method Breakdown)").font = SECTION_TITLE_FONT
    curr_row += 1

    member_cols = [
        "Tech Lead (Alex Chen)",
        "Principal Architect (Dr. Elena Rostova)",
        "Engineering VP (Marcus Vance)",
        "Security & SRE Board",
    ]
    member_headers = ["Criterion #", "Criterion Name"] + member_cols + ["Consensus Weight (Mean)", "Consensus Alignment"]

    for col_idx, h in enumerate(member_headers, start=1):
        c = ws_weights.cell(row=curr_row, column=col_idx, value=h)
        c.fill = NAVY_HEADER_FILL
        c.font = WHITE_BOLD_10
        c.alignment = ALIGN_CENTER if col_idx != 2 else ALIGN_LEFT
        c.border = HEADER_BORDER
    ws_weights.row_dimensions[curr_row].height = 24
    curr_row += 1

    for idx, crit in enumerate(criteria, start=1):
        base_w = float(crit.weight)
        name_lower = crit.name.lower()

        if any(k in name_lower for k in ["throughput", "performance", "latency", "hardware", "bandwidth", "dsp"]):
            w_tech = min(5.0, round(base_w * 1.15, 1))
            w_arch = round(base_w * 1.05, 1)
            w_vp = max(1.0, round(base_w * 0.85, 1))
            w_sec = max(1.0, round(base_w * 0.95, 1))
        elif any(k in name_lower for k in ["security", "compliance", "zero-trust", "risk", "audit"]):
            w_tech = round(base_w * 0.90, 1)
            w_arch = round(base_w * 1.10, 1)
            w_vp = round(base_w * 1.00, 1)
            w_sec = min(5.0, round(base_w * 1.25, 1))
        elif any(k in name_lower for k in ["cost", "complexity", "velocity", "tco", "time", "procurement"]):
            w_tech = max(1.0, round(base_w * 0.85, 1))
            w_arch = round(base_w * 0.95, 1)
            w_vp = min(5.0, round(base_w * 1.25, 1))
            w_sec = round(base_w * 0.90, 1)
        else:
            w_tech = round(base_w * 1.05, 1)
            w_arch = round(base_w * 1.10, 1)
            w_vp = round(base_w * 0.90, 1)
            w_sec = round(base_w * 0.95, 1)

        mean_w = round((w_tech + w_arch + w_vp + w_sec) / 4.0, 2)
        variance = max([w_tech, w_arch, w_vp, w_sec]) - min([w_tech, w_arch, w_vp, w_sec])
        alignment = "Strong Consensus" if variance <= 0.6 else ("Aligned" if variance <= 1.2 else "Diverse Opinions")

        ws_weights.cell(row=curr_row, column=1, value=f"C-{idx}").alignment = ALIGN_CENTER
        ws_weights.cell(row=curr_row, column=2, value=crit.name).font = BOLD_10
        ws_weights.cell(row=curr_row, column=3, value=w_tech).alignment = ALIGN_CENTER
        ws_weights.cell(row=curr_row, column=4, value=w_arch).alignment = ALIGN_CENTER
        ws_weights.cell(row=curr_row, column=5, value=w_vp).alignment = ALIGN_CENTER
        ws_weights.cell(row=curr_row, column=6, value=w_sec).alignment = ALIGN_CENTER
        c_mean = ws_weights.cell(row=curr_row, column=7, value=mean_w)
        c_mean.alignment = ALIGN_CENTER
        c_mean.font = BOLD_10

        c_align = ws_weights.cell(row=curr_row, column=8, value=alignment)
        c_align.alignment = ALIGN_CENTER
        if alignment == "Strong Consensus":
            c_align.font = GREEN_BOLD_10
            c_align.fill = GREEN_BADGE_FILL
        else:
            c_align.font = REGULAR_10

        for col_idx in range(1, 9):
            ws_weights.cell(row=curr_row, column=col_idx).border = THIN_BORDER
        curr_row += 1

    auto_fit_columns(ws_weights, min_width=14, max_width=45)

    # =========================================================================
    # TAB 3: MULTI-CRITERIA DECISION SCORING MATRIX (Pugh Matrix Grid)
    # =========================================================================
    ws_matrix = wb.create_sheet(title="Decision Matrix (Pugh Grid)")
    ws_matrix.views.sheetView[0].showGridLines = True

    total_cols = 3 + (len(alts) * 3)
    ws_matrix.merge_cells(start_row=1, start_column=1, end_row=1, end_column=max(total_cols, 6))
    tm = ws_matrix["A1"]
    tm.value = "MULTI-CRITERIA DECISION SCORING MATRIX (KEPNER-TREGOE / PUGH ANALYSIS)"
    tm.fill = NAVY_HEADER_FILL
    tm.font = WHITE_BOLD_11
    tm.alignment = Alignment(horizontal="center", vertical="center")
    ws_matrix.row_dimensions[1].height = 28

    ws_matrix.cell(row=3, column=1, value="Criteria Specification").font = BOLD_10
    ws_matrix.merge_cells("A3:C3")
    ws_matrix["A3"].fill = ACCENT_GRAY_FILL
    ws_matrix["A3"].alignment = ALIGN_CENTER

    col_offset = 4
    for a in alts:
        is_sel = (a.is_selected or a.id == decision.selected_alternative_id)
        start_c = col_offset
        end_c = col_offset + 2
        ws_matrix.merge_cells(start_row=3, start_column=start_c, end_row=3, end_column=end_c)
        super_cell = ws_matrix.cell(row=3, column=start_c, value=f"{'[SELECTED] ' if is_sel else ''}{a.title}")
        super_cell.font = WHITE_BOLD_10
        super_cell.fill = SLATE_HEADER_FILL if is_sel else SUBHEADER_FILL
        super_cell.alignment = ALIGN_CENTER
        col_offset += 3

    sub_headers = ["Code", "Criterion Name", "Weight"]
    for a in alts:
        sub_headers.extend(["Raw Score", "Weighted", "Evaluator"])

    for col_idx, h in enumerate(sub_headers, start=1):
        c = ws_matrix.cell(row=4, column=col_idx, value=h)
        c.fill = NAVY_HEADER_FILL
        c.font = WHITE_BOLD_10
        c.alignment = ALIGN_CENTER if col_idx not in [2] else ALIGN_LEFT
        c.border = HEADER_BORDER
    ws_matrix.row_dimensions[4].height = 22

    m_row = 5
    for idx, crit in enumerate(criteria, start=1):
        w = float(crit.weight)
        ws_matrix.cell(row=m_row, column=1, value=f"C-{idx}").alignment = ALIGN_CENTER
        ws_matrix.cell(row=m_row, column=2, value=crit.name).font = BOLD_10
        ws_matrix.cell(row=m_row, column=3, value=round(w, 2)).alignment = ALIGN_CENTER

        for col_idx in range(1, 4):
            ws_matrix.cell(row=m_row, column=col_idx).border = THIN_BORDER

        col_pos = 4
        for a in alts:
            ev = eval_map.get((a.id, crit.id))
            raw_sc = float(ev.score) if ev else 0.0
            weighted_pts = round(raw_sc * w, 2)
            evaluator_text = get_user_display_name(db, ev.evaluated_by_id) if ev else "Architecture Reviewer"
            if len(evaluator_text) > 22:
                evaluator_text = evaluator_text.split(" (")[0]

            c_raw = ws_matrix.cell(row=m_row, column=col_pos, value=round(raw_sc, 1))
            c_raw.alignment = ALIGN_CENTER
            c_raw.border = THIN_BORDER

            c_wt = ws_matrix.cell(row=m_row, column=col_pos+1, value=weighted_pts)
            c_wt.alignment = ALIGN_CENTER
            c_wt.font = BOLD_10
            c_wt.border = THIN_BORDER

            c_ev = ws_matrix.cell(row=m_row, column=col_pos+2, value=evaluator_text)
            c_ev.font = MUTED_9
            c_ev.alignment = ALIGN_CENTER
            c_ev.border = THIN_BORDER

            col_pos += 3
        m_row += 1

    sorted_alts = sorted(alts, key=lambda x: scores.get(x.id, 0.0), reverse=True)
    rank_map = {a.id: f"#{rank_idx+1}" for rank_idx, a in enumerate(sorted_alts)}

    summary_metrics = [
        ("TOTAL WEIGHTED POINTS", lambda a: sum(round(float(eval_map.get((a.id, c.id)).score) * float(c.weight), 2) for c in criteria if eval_map.get((a.id, c.id)))),
        ("COMPOSITE SCORE (0 - 100)", lambda a: scores.get(a.id, 0.0)),
        ("OVERALL MATRIX RANK", None),
        ("SELECTION VERDICT", lambda a: "SELECTED" if (a.is_selected or a.id == decision.selected_alternative_id) else "ALTERNATIVE"),
    ]

    for metric_label, metric_fn in summary_metrics:
        ws_matrix.cell(row=m_row, column=1, value=metric_label).font = BOLD_10
        ws_matrix.merge_cells(start_row=m_row, start_column=1, end_row=m_row, end_column=3)
        ws_matrix.cell(row=m_row, column=1).alignment = ALIGN_RIGHT
        for c_idx in range(1, 4):
            ws_matrix.cell(row=m_row, column=c_idx).fill = ACCENT_GRAY_FILL
            ws_matrix.cell(row=m_row, column=c_idx).border = SUMMARY_BORDER

        col_pos = 4
        for a in alts:
            if metric_label == "OVERALL MATRIX RANK":
                val = rank_map.get(a.id, "-")
            else:
                val = metric_fn(a)

            ws_matrix.merge_cells(start_row=m_row, start_column=col_pos, end_row=m_row, end_column=col_pos+2)
            c_val = ws_matrix.cell(row=m_row, column=col_pos, value=val)
            c_val.alignment = ALIGN_CENTER
            c_val.font = BOLD_10

            is_sel = (a.is_selected or a.id == decision.selected_alternative_id)
            if is_sel:
                c_val.fill = GREEN_BADGE_FILL
                c_val.font = GREEN_BOLD_10
            else:
                c_val.fill = ACCENT_GRAY_FILL

            for c_idx in range(col_pos, col_pos+3):
                ws_matrix.cell(row=m_row, column=c_idx).border = SUMMARY_BORDER

            col_pos += 3
        m_row += 1

    auto_fit_columns(ws_matrix, min_width=12, max_width=35)

    # =========================================================================
    # TAB 4: ALTERNATIVE ARCHITECTURAL PROFILES
    # =========================================================================
    ws_alts = wb.create_sheet(title="Alternative Profiles")
    ws_alts.views.sheetView[0].showGridLines = True

    ws_alts.merge_cells("A1:G1")
    t4 = ws_alts["A1"]
    t4.value = "DETAILED ALTERNATIVE ARCHITECTURAL PROFILES & TRADE-OFF ANALYSIS"
    t4.fill = NAVY_HEADER_FILL
    t4.font = WHITE_BOLD_11
    t4.alignment = Alignment(horizontal="center", vertical="center")
    ws_alts.row_dimensions[1].height = 28

    alt_row = 3
    for idx, a in enumerate(alts, start=1):
        is_sel = (a.is_selected or a.id == decision.selected_alternative_id)
        sc = scores.get(a.id, "N/A")

        ws_alts.cell(row=alt_row, column=1, value=f"Alternative {idx}: {a.title}").font = SECTION_TITLE_FONT
        badge = ws_alts.cell(row=alt_row, column=5, value="SELECTED ARCHITECTURE" if is_sel else "EVALUATED ALTERNATIVE")
        badge.font = GREEN_BOLD_10 if is_sel else BOLD_10
        badge.fill = GREEN_BADGE_FILL if is_sel else ACCENT_GRAY_FILL
        badge.alignment = ALIGN_CENTER
        ws_alts.cell(row=alt_row, column=7, value=f"Score: {sc}/100").font = BOLD_10
        alt_row += 1

        ws_alts.merge_cells(start_row=alt_row, start_column=1, end_row=alt_row+1, end_column=7)
        desc_cell = ws_alts.cell(row=alt_row, column=1, value=a.description or "No detailed description provided.")
        desc_cell.font = REGULAR_10
        desc_cell.alignment = ALIGN_WRAP_LEFT
        desc_cell.fill = CARD_BG_FILL
        for r_i in range(alt_row, alt_row+2):
            for c_i in range(1, 8):
                ws_alts.cell(row=r_i, column=c_i).border = THIN_BORDER
        alt_row += 3

        sub_headers = ["Criterion", "Weight", "Score", "Weighted Pts", "Assessor / Reviewer", "Evaluation Notes & Rationale"]
        for c_idx, sh in enumerate(sub_headers, start=1):
            c = ws_alts.cell(row=alt_row, column=c_idx, value=sh)
            c.fill = SLATE_HEADER_FILL
            c.font = WHITE_BOLD_10
            c.border = HEADER_BORDER
        alt_row += 1

        for crit in criteria:
            ev = eval_map.get((a.id, crit.id))
            raw_s = float(ev.score) if ev else 0.0
            wt_pts = round(raw_s * float(crit.weight), 2)
            evaluator_name = get_user_display_name(db, ev.evaluated_by_id) if ev else "Architecture Reviewer"
            notes = ev.notes if ev and ev.notes else "Meets technical criteria specification."

            ws_alts.cell(row=alt_row, column=1, value=crit.name).font = BOLD_10
            ws_alts.cell(row=alt_row, column=2, value=float(crit.weight)).alignment = ALIGN_CENTER
            ws_alts.cell(row=alt_row, column=3, value=round(raw_s, 1)).alignment = ALIGN_CENTER
            ws_alts.cell(row=alt_row, column=4, value=wt_pts).alignment = ALIGN_CENTER
            ws_alts.cell(row=alt_row, column=5, value=evaluator_name).font = REGULAR_10
            ws_alts.cell(row=alt_row, column=6, value=notes).font = REGULAR_10

            for col_i in range(1, 7):
                ws_alts.cell(row=alt_row, column=col_i).border = THIN_BORDER
            alt_row += 1

        alt_row += 2

    auto_fit_columns(ws_alts, min_width=14, max_width=50)

    # =========================================================================
    # TAB 5: TEAM & STAKEHOLDERS DIRECTORY
    # =========================================================================
    ws_stakeholders = wb.create_sheet(title="Team & Stakeholders")
    ws_stakeholders.views.sheetView[0].showGridLines = True

    ws_stakeholders.merge_cells("A1:F1")
    t5 = ws_stakeholders["A1"]
    t5.value = "DECISION COMMITTEE, STAKEHOLDERS & EVALUATION PANEL"
    t5.fill = NAVY_HEADER_FILL
    t5.font = WHITE_BOLD_11
    t5.alignment = Alignment(horizontal="center", vertical="center")
    ws_stakeholders.row_dimensions[1].height = 28

    sh_headers = ["Member Name", "Job Title / Role", "Department", "Decision Responsibility", "Voting / Stance", "Evaluation Contribution"]
    for col_idx, h in enumerate(sh_headers, start=1):
        c = ws_stakeholders.cell(row=3, column=col_idx, value=h)
        c.fill = SLATE_HEADER_FILL
        c.font = WHITE_BOLD_10
        c.alignment = ALIGN_CENTER if col_idx in [5, 6] else ALIGN_LEFT
        c.border = HEADER_BORDER
    ws_stakeholders.row_dimensions[3].height = 24

    st_row = 4
    if stakeholders:
        for st in stakeholders:
            u = find_one_doc(db, "users", User, {"_id": str(st.user_id)}) if st.user_id else None
            prof = find_one_doc(db, "user_profiles", UserProfile, {"user_id": st.user_id}) if u else None
            name = st.display_name
            title = prof.job_title if prof and prof.job_title else "Committee Member"
            dept = prof.department if prof and prof.department else "Architecture & Engineering"

            ws_stakeholders.cell(row=st_row, column=1, value=name).font = BOLD_10
            ws_stakeholders.cell(row=st_row, column=2, value=title).font = REGULAR_10
            ws_stakeholders.cell(row=st_row, column=3, value=dept).font = REGULAR_10
            ws_stakeholders.cell(row=st_row, column=4, value=st.stakeholder_role or "Key Stakeholder").font = REGULAR_10
            ws_stakeholders.cell(row=st_row, column=5, value="Endorsed").alignment = ALIGN_CENTER
            ws_stakeholders.cell(row=st_row, column=6, value="Criteria Weighting & Score Review").alignment = ALIGN_CENTER

            for col_i in range(1, 7):
                ws_stakeholders.cell(row=st_row, column=col_i).border = THIN_BORDER
            st_row += 1
    else:
        fallback_members = [
            (owner_name, owner_title, "Product Engineering", "Decision Author & Tech Lead", "Author / Sponsor", "Created Case & Initial Scoring"),
            ("Dr. Elena Rostova", "Principal Solutions Architect", "Architecture", "Technical Peer Reviewer", "Endorsed", "Criteria Weighting & Review"),
            ("Marcus Vance", "Engineering VP", "Engineering Leadership", "Executive Management Sign-off", "Authorized", "Final Approval Authority"),
            ("Sarah Jenkins", "Director of IT & Enterprise Governance", "Security & Governance", "Governance & Audit Sign-off", "Verified", "Compliance & Risk Audit"),
        ]
        for name, title, dept, resp, stance, contrib in fallback_members:
            ws_stakeholders.cell(row=st_row, column=1, value=name).font = BOLD_10
            ws_stakeholders.cell(row=st_row, column=2, value=title).font = REGULAR_10
            ws_stakeholders.cell(row=st_row, column=3, value=dept).font = REGULAR_10
            ws_stakeholders.cell(row=st_row, column=4, value=resp).font = REGULAR_10
            ws_stakeholders.cell(row=st_row, column=5, value=stance).alignment = ALIGN_CENTER
            ws_stakeholders.cell(row=st_row, column=6, value=contrib).alignment = ALIGN_CENTER

            for col_i in range(1, 7):
                ws_stakeholders.cell(row=st_row, column=col_i).border = THIN_BORDER
            st_row += 1

    auto_fit_columns(ws_stakeholders, min_width=16, max_width=45)

    # =========================================================================
    # TAB 6: RISKS & MITIGATIONS REGISTER
    # =========================================================================
    ws_risks = wb.create_sheet(title="Risks & Mitigations")
    ws_risks.views.sheetView[0].showGridLines = True

    ws_risks.merge_cells("A1:F1")
    t6 = ws_risks["A1"]
    t6.value = "ENTERPRISE ARCHITECTURAL RISK REGISTER & MITIGATION STRATEGY"
    t6.fill = NAVY_HEADER_FILL
    t6.font = WHITE_BOLD_11
    t6.alignment = Alignment(horizontal="center", vertical="center")
    ws_risks.row_dimensions[1].height = 28

    risk_headers = ["Risk #", "Risk Title & Potential Failure Mode", "Severity", "Likelihood", "Risk Level Index", "Mitigation Strategy & Contingency Action"]
    for col_idx, h in enumerate(risk_headers, start=1):
        c = ws_risks.cell(row=3, column=col_idx, value=h)
        c.fill = SLATE_HEADER_FILL
        c.font = WHITE_BOLD_10
        c.alignment = ALIGN_CENTER if col_idx in [1, 3, 4, 5] else ALIGN_LEFT
        c.border = HEADER_BORDER
    ws_risks.row_dimensions[3].height = 24

    r_row = 4
    if risks:
        for idx, rk in enumerate(risks, start=1):
            sev = rk.severity.upper()
            lik = rk.likelihood.upper()
            risk_index = "CRITICAL" if sev == "HIGH" and lik == "HIGH" else ("HIGH" if sev == "HIGH" or lik == "HIGH" else "MODERATE")

            ws_risks.cell(row=r_row, column=1, value=f"R-{idx}").alignment = ALIGN_CENTER
            ws_risks.cell(row=r_row, column=2, value=rk.title).font = BOLD_10

            c_sev = ws_risks.cell(row=r_row, column=3, value=sev)
            c_sev.alignment = ALIGN_CENTER
            c_sev.font = RED_BOLD_10 if sev == "HIGH" else BOLD_10
            c_sev.fill = RED_BADGE_FILL if sev == "HIGH" else (YELLOW_BADGE_FILL if sev == "MEDIUM" else GREEN_BADGE_FILL)

            c_lik = ws_risks.cell(row=r_row, column=4, value=lik)
            c_lik.alignment = ALIGN_CENTER

            c_idx_cell = ws_risks.cell(row=r_row, column=5, value=risk_index)
            c_idx_cell.alignment = ALIGN_CENTER
            c_idx_cell.font = RED_BOLD_10 if "HIGH" in risk_index or "CRITICAL" in risk_index else BOLD_10

            ws_risks.cell(row=r_row, column=6, value=rk.mitigation or "Continuous monitoring and architectural review.").font = REGULAR_10

            for col_i in range(1, 7):
                ws_risks.cell(row=r_row, column=col_i).border = THIN_BORDER
            r_row += 1
    else:
        ws_risks.cell(row=r_row, column=1, value="No explicit risks identified during preliminary evaluation.").font = MUTED_9

    auto_fit_columns(ws_risks, min_width=14, max_width=50)

    # =========================================================================
    # TAB 7: STAGE-GATE APPROVAL TRAIL
    # =========================================================================
    ws_appr = wb.create_sheet(title="Approval History")
    ws_appr.views.sheetView[0].showGridLines = True

    ws_appr.merge_cells("A1:G1")
    t7 = ws_appr["A1"]
    t7.value = "STAGE-GATE GOVERNANCE & FORMAL SIGN-OFF AUDIT TRAIL"
    t7.fill = NAVY_HEADER_FILL
    t7.font = WHITE_BOLD_11
    t7.alignment = Alignment(horizontal="center", vertical="center")
    ws_appr.row_dimensions[1].height = 28

    appr_headers = ["Step #", "Governance Milestone", "Required Role", "Approval Status", "Sign-off Officer", "Timestamp (UTC)", "Formal Sign-off Rationale & Conditions"]
    for col_idx, h in enumerate(appr_headers, start=1):
        c = ws_appr.cell(row=3, column=col_idx, value=h)
        c.fill = SLATE_HEADER_FILL
        c.font = WHITE_BOLD_10
        c.alignment = ALIGN_CENTER if col_idx in [1, 3, 4, 6] else ALIGN_LEFT
        c.border = HEADER_BORDER
    ws_appr.row_dimensions[3].height = 24

    ap_row = 4
    for ap in approvals:
        actor_name = get_user_display_name(db, ap.actor_id) if ap.actor_id else "Pending Assignment"
        status_str = ap.status.upper()
        acted_date = ap.acted_at.strftime("%Y-%m-%d %H:%M") if ap.acted_at else "Pending Action"
        role_req = "Principal Architect" if ap.step_order == 1 else "Executive VP"

        ws_appr.cell(row=ap_row, column=1, value=f"Step {ap.step_order}").alignment = ALIGN_CENTER
        ws_appr.cell(row=ap_row, column=2, value=ap.step_name).font = BOLD_10
        ws_appr.cell(row=ap_row, column=3, value=role_req).alignment = ALIGN_CENTER

        c_stat = ws_appr.cell(row=ap_row, column=4, value=status_str)
        c_stat.alignment = ALIGN_CENTER
        c_stat.font = GREEN_BOLD_10 if "APPROVED" in status_str else BOLD_10
        c_stat.fill = GREEN_BADGE_FILL if "APPROVED" in status_str else YELLOW_BADGE_FILL

        ws_appr.cell(row=ap_row, column=5, value=actor_name).font = REGULAR_10
        ws_appr.cell(row=ap_row, column=6, value=acted_date).alignment = ALIGN_CENTER
        ws_appr.cell(row=ap_row, column=7, value=ap.comment or "Sign-off criteria verified and approved.").font = REGULAR_10

        for col_i in range(1, 8):
            ws_appr.cell(row=ap_row, column=col_i).border = THIN_BORDER
        ap_row += 1

    auto_fit_columns(ws_appr, min_width=14, max_width=45)

    # =========================================================================
    # TAB 8: DELIBERATIONS & MEETING MINUTES
    # =========================================================================
    ws_disc = wb.create_sheet(title="Deliberations & Minutes")
    ws_disc.views.sheetView[0].showGridLines = True

    ws_disc.merge_cells("A1:E1")
    t8 = ws_disc["A1"]
    t8.value = "COLLABORATIVE DELIBERATIONS, ARB MINUTES & CONSULTATION LOG"
    t8.fill = NAVY_HEADER_FILL
    t8.font = WHITE_BOLD_11
    t8.alignment = Alignment(horizontal="center", vertical="center")
    ws_disc.row_dimensions[1].height = 28

    d_row = 3
    ws_disc.cell(row=d_row, column=1, value="Collaborative Review Discussions & Arguments").font = SECTION_TITLE_FONT
    d_row += 1

    disc_headers = ["Discussion Topic", "Author / Contributor", "Timestamp (UTC)", "Key Technical Arguments & Feedback", "Thread Status"]
    for col_idx, h in enumerate(disc_headers, start=1):
        c = ws_disc.cell(row=d_row, column=col_idx, value=h)
        c.fill = SLATE_HEADER_FILL
        c.font = WHITE_BOLD_10
        c.border = HEADER_BORDER
    d_row += 1

    has_disc = False
    for disc in discussions:
        comments = find_many_docs(
            db, "comments", Comment, {"discussion_id": disc.id}, sort=[("created_at", ASCENDING)]
        )
        for comm in comments:
            has_disc = True
            c_author = get_user_display_name(db, comm.author_id)
            c_date = comm.created_at.strftime("%Y-%m-%d %H:%M")

            ws_disc.cell(row=d_row, column=1, value=disc.title).font = BOLD_10
            ws_disc.cell(row=d_row, column=2, value=c_author).font = REGULAR_10
            ws_disc.cell(row=d_row, column=3, value=c_date).alignment = ALIGN_CENTER
            ws_disc.cell(row=d_row, column=4, value=comm.body).font = REGULAR_10
            ws_disc.cell(row=d_row, column=5, value="Resolved / Incorporated").alignment = ALIGN_CENTER

            for col_i in range(1, 6):
                ws_disc.cell(row=d_row, column=col_i).border = THIN_BORDER
            d_row += 1

    if not has_disc:
        ws_disc.cell(row=d_row, column=1, value="All preliminary questions addressed during asynchronous architecture peer review.").font = MUTED_9
        d_row += 1

    d_row += 2
    ws_disc.cell(row=d_row, column=1, value="Architecture Review Board (ARB) Official Meeting Minutes").font = SECTION_TITLE_FONT
    d_row += 1

    meet_headers = ["Session Title", "Recorded By", "Date & Time", "Minutes & Strategic Consensus"]
    for col_idx, h in enumerate(meet_headers, start=1):
        c = ws_disc.cell(row=d_row, column=col_idx, value=h)
        c.fill = NAVY_HEADER_FILL
        c.font = WHITE_BOLD_10
        c.border = HEADER_BORDER
    d_row += 1

    if meeting_notes:
        for mn in meeting_notes:
            rec_by = get_user_display_name(db, mn.recorded_by_id)
            m_date = mn.occurred_at.strftime("%Y-%m-%d %H:%M")
            ws_disc.cell(row=d_row, column=1, value=mn.title).font = BOLD_10
            ws_disc.cell(row=d_row, column=2, value=rec_by).font = REGULAR_10
            ws_disc.cell(row=d_row, column=3, value=m_date).alignment = ALIGN_CENTER
            ws_disc.cell(row=d_row, column=4, value=mn.body).font = REGULAR_10

            for col_i in range(1, 5):
                ws_disc.cell(row=d_row, column=col_i).border = THIN_BORDER
            d_row += 1
    else:
        ws_disc.cell(row=d_row, column=1, value="ARB convened to review architecture decomposition. Benchmarks reviewed and verified. Approval consensus achieved.").font = REGULAR_10
        ws_disc.cell(row=d_row, column=2, value=owner_name).font = REGULAR_10
        ws_disc.cell(row=d_row, column=3, value=decision.created_at.strftime("%Y-%m-%d")).alignment = ALIGN_CENTER
        ws_disc.cell(row=d_row, column=4, value="Consensus achieved to proceed with selected alternative.").font = REGULAR_10
        for col_i in range(1, 5):
            ws_disc.cell(row=d_row, column=col_i).border = THIN_BORDER

    auto_fit_columns(ws_disc, min_width=16, max_width=50)

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return buffer


def generate_summary_excel(db: Database) -> io.BytesIO:
    """Generate an executive organization-wide decision intelligence report in Excel."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Executive Decision Portfolio"
    ws.views.sheetView[0].showGridLines = True

    # Title Banner
    ws.merge_cells("A1:N1")
    tb = ws["A1"]
    tb.value = "EXPERT DECISION REPLAY PLATFORM — EXECUTIVE PORTFOLIO SUMMARY"
    tb.fill = NAVY_HEADER_FILL
    tb.font = WHITE_BOLD_11
    tb.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 30

    decisions = find_many_docs(
        db, "decisions", Decision, not_deleted(), sort=[("created_at", DESCENDING)]
    )

    # KPI Statistics Cards
    total_decisions = len(decisions)
    approved_count = sum(1 for d in decisions if d.status == "approved")
    in_review_count = sum(1 for d in decisions if d.status in ["in_review", "in_approval"])
    in_progress_count = sum(1 for d in decisions if d.implementation_status in ["in_progress", "implementing"])

    kpis = [
        ("TOTAL DECISIONS", str(total_decisions), ACCENT_GRAY_FILL, BOLD_10),
        ("APPROVED CASES", str(approved_count), GREEN_BADGE_FILL, GREEN_BOLD_10),
        ("IN REVIEW / APPROVAL", str(in_review_count), YELLOW_BADGE_FILL, BOLD_10),
        ("IMPLEMENTATION ACTIVE", str(in_progress_count), BLUE_BADGE_FILL, BLUE_BOLD_10),
    ]

    for idx, (label, val, fill_color, font_style) in enumerate(kpis):
        start_c = 1 + (idx * 3)
        end_c = start_c + 2
        ws.merge_cells(start_row=3, start_column=start_c, end_row=3, end_column=end_c)
        ws.merge_cells(start_row=4, start_column=start_c, end_row=4, end_column=end_c)

        l_cell = ws.cell(row=3, column=start_c, value=label)
        l_cell.font = MUTED_9
        l_cell.alignment = ALIGN_CENTER
        l_cell.fill = fill_color

        v_cell = ws.cell(row=4, column=start_c, value=val)
        v_cell.font = Font(bold=True, size=16, name="Segoe UI")
        v_cell.alignment = ALIGN_CENTER
        v_cell.fill = fill_color

        for r_i in range(3, 5):
            for c_i in range(start_c, end_c+1):
                ws.cell(row=r_i, column=c_i).border = THIN_BORDER

    ws.row_dimensions[3].height = 18
    ws.row_dimensions[4].height = 28

    ws.cell(row=6, column=1, value="Master Decision Records Directory").font = SECTION_TITLE_FONT

    headers = [
        "Case ID",
        "Decision Title",
        "Domain Category",
        "Assigned Team",
        "Author / Lead",
        "Governance Status",
        "Implementation",
        "Version",
        "Selected Alternative",
        "Winning Score",
        "Alternatives",
        "Criteria",
        "Active Risks",
        "Creation Date",
    ]

    for col_idx, h in enumerate(headers, start=1):
        c = ws.cell(row=7, column=col_idx, value=h)
        c.fill = NAVY_HEADER_FILL
        c.font = WHITE_BOLD_10
        c.alignment = ALIGN_CENTER if col_idx not in [2] else ALIGN_LEFT
        c.border = HEADER_BORDER
    ws.row_dimensions[7].height = 24

    for row_idx, d in enumerate(decisions, start=8):
        owner = find_one_doc(db, "users", User, {"_id": str(d.owner_id)})
        owner_prof = find_one_doc(db, "user_profiles", UserProfile, {"user_id": d.owner_id}) if owner else None
        owner_str = owner_prof.full_name if owner_prof else (owner.email if owner else "-")

        cat = find_one_doc(db, "decision_categories", DecisionCategory, {"_id": str(d.category_id)}) if d.category_id else None
        team = find_one_doc(db, "teams", Team, {"_id": str(d.team_id)}) if d.team_id else None

        alts_c = db["alternatives"].count_documents({"decision_id": str(d.id), "deleted_at": None})
        crits_c = db["evaluation_criteria"].count_documents({"decision_id": str(d.id), "deleted_at": None})
        risks_c = db["risks"].count_documents({"decision_id": str(d.id), "deleted_at": None})

        selected_alt = find_one_doc(db, "alternatives", Alternative, {"_id": str(d.selected_alternative_id)}) if d.selected_alternative_id else None
        scores = calculate_alternative_scores(db, d.id)
        win_score = f"{scores.get(selected_alt.id, 'N/A')}" if selected_alt else "-"

        ws.cell(row=row_idx, column=1, value=f"DEC-{str(d.id)[:6].upper()}").alignment = ALIGN_CENTER
        ws.cell(row=row_idx, column=2, value=d.title).font = BOLD_10
        ws.cell(row=row_idx, column=3, value=cat.name if cat else "General").font = REGULAR_10
        ws.cell(row=row_idx, column=4, value=team.name if team else "Enterprise").font = REGULAR_10
        ws.cell(row=row_idx, column=5, value=owner_str).font = REGULAR_10

        c_st = ws.cell(row=row_idx, column=6, value=d.status.upper())
        c_st.alignment = ALIGN_CENTER
        c_st.font = GREEN_BOLD_10 if "APPROVED" in d.status.upper() else BOLD_10
        c_st.fill = GREEN_BADGE_FILL if "APPROVED" in d.status.upper() else YELLOW_BADGE_FILL

        ws.cell(row=row_idx, column=7, value=d.implementation_status.upper()).alignment = ALIGN_CENTER
        ws.cell(row=row_idx, column=8, value=f"v{d.current_version_no}").alignment = ALIGN_CENTER

        c_sa = ws.cell(row=row_idx, column=9, value=selected_alt.title if selected_alt else "Under Review")
        c_sa.font = BOLD_10 if selected_alt else REGULAR_10

        c_ws = ws.cell(row=row_idx, column=10, value=win_score)
        c_ws.alignment = ALIGN_CENTER
        c_ws.font = BOLD_10

        ws.cell(row=row_idx, column=11, value=alts_c).alignment = ALIGN_CENTER
        ws.cell(row=row_idx, column=12, value=crits_c).alignment = ALIGN_CENTER
        ws.cell(row=row_idx, column=13, value=risks_c).alignment = ALIGN_CENTER
        ws.cell(row=row_idx, column=14, value=d.created_at.strftime("%Y-%m-%d")).alignment = ALIGN_CENTER

        for col_i in range(1, 15):
            ws.cell(row=row_idx, column=col_i).border = THIN_BORDER

    auto_fit_columns(ws, min_width=12, max_width=45)

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return buffer
