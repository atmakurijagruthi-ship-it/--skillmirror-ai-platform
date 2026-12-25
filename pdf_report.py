"""Professional PDF Performance Report Generator for SkillMirror.

Builds a branded, multi-section PDF report strictly from the logged-in
student's real SQLite records across:
1. English Speaking Practice
2. Interview Preparation
3. Personalized Improvement Recommendations
4. Achievements & Rewards

Uses ReportLab Platypus (pure Python) with XML escaping on all dynamic text
so user answers, AI feedback, and symbols never crash PDF rendering.
"""

from datetime import datetime
import io
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    HRFlowable,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

# Brand color palette
NAVY = colors.HexColor("#0f172a")
INDIGO = colors.HexColor("#4f46e5")
CYAN = colors.HexColor("#0891b2")
EMERALD = colors.HexColor("#059669")
AMBER = colors.HexColor("#d97706")
ROSE = colors.HexColor("#dc2626")
SLATE_TEXT = colors.HexColor("#1e293b")
MUTED = colors.HexColor("#64748b")
LIGHT_BG = colors.HexColor("#f1f5f9")
SOFT_INDIGO = colors.HexColor("#eef2ff")
SOFT_CYAN = colors.HexColor("#ecfeff")
BORDER = colors.HexColor("#cbd5e1")
WHITE = colors.white


def _esc(val):
    return escape(str(val or "").strip())


def _score_text(val, suffix="/10"):
    return f"{val}{suffix}" if val is not None else "No data"


def _status_color(score):
    if score is None:
        return MUTED
    if score >= 7.5:
        return EMERALD
    if score >= 4.5:
        return AMBER
    return ROSE


def _bar_table(pct, fill_color=INDIGO, width=1.65 * inch, height=7):
    """Render a crisp horizontal vector progress bar as a two-cell ReportLab table."""
    clamped = max(0, min(100, int(round(pct or 0))))
    filled_w = width * (clamped / 100.0)
    empty_w = width - filled_w
    if clamped <= 0:
        t = Table([[""]], colWidths=[width], rowHeights=[height])
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#e2e8f0"))]))
        return t
    if clamped >= 100:
        t = Table([[""]], colWidths=[width], rowHeights=[height])
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), fill_color)]))
        return t
    t = Table([["", ""]], colWidths=[filled_w, empty_w], rowHeights=[height])
    t.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (0, 0), fill_color),
                ("BACKGROUND", (1, 0), (1, 0), colors.HexColor("#e2e8f0")),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    return t


def generate_student_pdf_report(
    user,
    english_data,
    english_journey,
    interview_data,
    achievements_data,
):
    """Generate a personalized PDF bytes buffer strictly for `user`."""
    buf = io.BytesIO()
    generated_at = datetime.now().astimezone().strftime("%B %d, %Y at %I:%M %p")
    page_w, _ = A4
    usable_w = page_w - 1.1 * inch

    def _draw_footer(canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(BORDER)
        canvas.setLineWidth(0.5)
        canvas.line(0.55 * inch, 0.58 * inch, page_w - 0.55 * inch, 0.58 * inch)
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(MUTED)
        footer_left = f"SkillMirror Performance Report  |  Private report for {user.get('full_name', '')} ({user.get('email', '')})"
        canvas.drawString(0.55 * inch, 0.42 * inch, footer_left[:100])
        canvas.drawRightString(page_w - 0.55 * inch, 0.42 * inch, f"Page {doc.page}")
        canvas.restoreState()

    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=0.55 * inch,
        rightMargin=0.55 * inch,
        topMargin=0.52 * inch,
        bottomMargin=0.72 * inch,
        title=f"SkillMirror Report - {user.get('full_name', 'Student')}",
        author="SkillMirror AI Coach",
    )

    styles = getSampleStyleSheet()
    s_brand = ParagraphStyle("SMBrand", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=11, textColor=colors.HexColor("#67e8f9"), spaceAfter=4)
    s_title = ParagraphStyle("SMTitle", parent=styles["Heading1"], fontName="Helvetica-Bold", fontSize=21, leading=25, textColor=WHITE, spaceAfter=4)
    s_sub = ParagraphStyle("SMSub", parent=styles["Normal"], fontName="Helvetica", fontSize=9.5, textColor=colors.HexColor("#cbd5e1"))
    s_sec = ParagraphStyle("SMSec", parent=styles["Heading2"], fontName="Helvetica-Bold", fontSize=13, textColor=NAVY, spaceBefore=14, spaceAfter=6)
    s_sec_sub = ParagraphStyle("SMSecSub", parent=styles["Normal"], fontName="Helvetica", fontSize=9, textColor=MUTED, spaceAfter=6)
    s_body = ParagraphStyle("SMBody", parent=styles["Normal"], fontName="Helvetica", fontSize=9.2, leading=13, textColor=SLATE_TEXT)
    s_kpi_val = ParagraphStyle("SMKpiVal", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=14, textColor=NAVY, alignment=1)
    s_kpi_lbl = ParagraphStyle("SMKpiLbl", parent=styles["Normal"], fontName="Helvetica", fontSize=7.5, textColor=MUTED, alignment=1)
    s_tbl_hdr = ParagraphStyle("SMTblHdr", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=8.5, textColor=WHITE)
    s_tbl_cell = ParagraphStyle("SMTblCell", parent=styles["Normal"], fontName="Helvetica", fontSize=8.6, leading=11.5, textColor=SLATE_TEXT)
    s_muted = ParagraphStyle("SMMuted", parent=styles["Normal"], fontName="Helvetica-Oblique", fontSize=8.8, textColor=MUTED)

    story = []

    # ---- Branded Header Banner ----
    role_line = f"  |  Target Role: {_esc(user.get('target_role'))}" if user.get("target_role") else ""
    banner_html = [
        [
            Paragraph("SKILLMIRROR  &bull;  AI-POWERED PERSONAL SKILL DEVELOPMENT COACH", s_brand),
        ],
        [
            Paragraph("Student Performance Report", s_title),
        ],
        [
            Paragraph(
                f"<b>{_esc(user.get('full_name'))}</b>  &bull;  {_esc(user.get('email'))}{role_line}<br/>"
                f"Level: {_esc(user.get('experience_level') or 'Fresher')}  &bull;  Generated on {_esc(generated_at)}",
                s_sub,
            ),
        ],
    ]
    banner = Table(banner_html, colWidths=[usable_w])
    banner.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), NAVY),
                ("LINEABOVE", (0, 0), (-1, 0), 3.5, CYAN),
                ("LEFTPADDING", (0, 0), (-1, -1), 18),
                ("RIGHTPADDING", (0, 0), (-1, -1), 18),
                ("TOPPADDING", (0, 0), (-1, 0), 14),
                ("BOTTOMPADDING", (0, -1), (-1, -1), 15),
                ("TOPPADDING", (0, 1), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 0), (-1, 1), 2),
            ]
        )
    )
    story.append(banner)
    story.append(Spacer(1, 10))

    # =====================================================================
    # SECTION 1: ENGLISH SPEAKING PRACTICE
    # =====================================================================
    story.append(Paragraph("1. English Speaking Practice", s_sec))
    story.append(HRFlowable(width="100%", thickness=1, color=INDIGO, spaceAfter=7))

    eng_plan_pct = english_journey.get("completion_pct", 0)
    eng_plan_done = english_journey.get("completed_count", 0)
    eng_plan_total = english_journey.get("total_days", 0)
    eng_plan_text = f"{eng_plan_pct}% ({eng_plan_done}/{eng_plan_total} days)" if eng_plan_total else "No plan yet"

    eng_kpis = [
        [
            Paragraph(str(english_data.get("total_sessions", 0)), s_kpi_val),
            Paragraph(_score_text(english_data.get("avg_score")), s_kpi_val),
            Paragraph(_esc(english_data.get("total_speaking_formatted", "0s")), s_kpi_val),
            Paragraph(f"{english_data.get('current_streak', 0)}d", s_kpi_val),
            Paragraph(_esc(eng_plan_text), s_kpi_val),
        ],
        [
            Paragraph("TOTAL SESSIONS", s_kpi_lbl),
            Paragraph("AVG SPEAKING SCORE", s_kpi_lbl),
            Paragraph("SPEAKING TIME", s_kpi_lbl),
            Paragraph("CURRENT STREAK", s_kpi_lbl),
            Paragraph("7-DAY JOURNEY", s_kpi_lbl),
        ],
    ]
    eng_kpi_tbl = Table(eng_kpis, colWidths=[usable_w / 5.0] * 5)
    eng_kpi_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), SOFT_INDIGO),
                ("BOX", (0, 0), (-1, -1), 0.7, colors.HexColor("#c7d2fe")),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e0e7ff")),
                ("TOPPADDING", (0, 0), (-1, 0), 10),
                ("BOTTOMPADDING", (0, 0), (-1, 0), 2),
                ("TOPPADDING", (0, 1), (-1, 1), 0),
                ("BOTTOMPADDING", (0, 1), (-1, 1), 9),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    story.append(eng_kpi_tbl)
    story.append(Spacer(1, 8))

    if english_data.get("total_sessions", 0) == 0:
        story.append(Paragraph("No English Speaking practice sessions recorded yet. Complete your first session to populate skill analytics.", s_muted))
    else:
        story.append(
            Paragraph(
                "Skill Analysis (Fluency maps to clarity &amp; flow; Confidence maps to communication skills)",
                s_sec_sub,
            )
        )
        skill_rows = [[
            Paragraph("Skill", s_tbl_hdr),
            Paragraph("Average Score", s_tbl_hdr),
            Paragraph("Progress", s_tbl_hdr),
            Paragraph("Status", s_tbl_hdr),
            Paragraph("Evaluations", s_tbl_hdr),
        ]]
        for sk in english_data.get("skills", []):
            sc = sk.get("avg_score")
            bar_color = _status_color(sc)
            skill_rows.append([
                Paragraph(f"<b>{_esc(sk['label'])}</b>", s_tbl_cell),
                Paragraph(_score_text(sc), s_tbl_cell),
                _bar_table(sk.get("pct", 0), fill_color=bar_color),
                Paragraph(_esc(sk.get("status", "No data")), s_tbl_cell),
                Paragraph(str(sk.get("count", 0)), s_tbl_cell),
            ])
        sk_tbl = Table(skill_rows, colWidths=[1.65 * inch, 1.0 * inch, 1.85 * inch, 1.05 * inch, usable_w - 5.55 * inch])
        sk_tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), INDIGO),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, LIGHT_BG]),
                    ("GRID", (0, 0), (-1, -1), 0.4, BORDER),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 7),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                    ("TOPPADDING", (0, 0), (-1, -1), 6),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        story.append(sk_tbl)

    story.append(Spacer(1, 6))

    # =====================================================================
    # SECTION 2: INTERVIEW PREPARATION
    # =====================================================================
    story.append(Paragraph("2. Interview Preparation", s_sec))
    story.append(HRFlowable(width="100%", thickness=1, color=CYAN, spaceAfter=7))

    int_plan_pct = interview_data.get("plan_completion_pct", 0)
    int_plan_done = interview_data.get("plan_completed", 0)
    int_plan_total = interview_data.get("plan_total", 0)
    int_plan_text = f"{int_plan_pct}% ({int_plan_done}/{int_plan_total} days)" if int_plan_total else "No plan yet"

    int_kpis = [
        [
            Paragraph(str(interview_data.get("total_interviews", 0)), s_kpi_val),
            Paragraph(_score_text(interview_data.get("hr_avg")), s_kpi_val),
            Paragraph(_score_text(interview_data.get("technical_avg")), s_kpi_val),
            Paragraph(_score_text(interview_data.get("coding_avg")), s_kpi_val),
            Paragraph(
                f"{interview_data.get('readiness_pct', 0)}%" if interview_data.get("overall_avg") is not None else "No data",
                s_kpi_val,
            ),
        ],
        [
            Paragraph("MOCK INTERVIEWS", s_kpi_lbl),
            Paragraph("HR SCORE", s_kpi_lbl),
            Paragraph("TECHNICAL SCORE", s_kpi_lbl),
            Paragraph("CODING SCORE", s_kpi_lbl),
            Paragraph("READINESS", s_kpi_lbl),
        ],
    ]
    int_kpi_tbl = Table(int_kpis, colWidths=[usable_w / 5.0] * 5)
    int_kpi_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), SOFT_CYAN),
                ("BOX", (0, 0), (-1, -1), 0.7, colors.HexColor("#a5f3fc")),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cffafe")),
                ("TOPPADDING", (0, 0), (-1, 0), 10),
                ("BOTTOMPADDING", (0, 0), (-1, 0), 2),
                ("TOPPADDING", (0, 1), (-1, 1), 0),
                ("BOTTOMPADDING", (0, 1), (-1, 1), 9),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    story.append(int_kpi_tbl)
    story.append(Spacer(1, 6))
    story.append(
        Paragraph(
            f"<b>Completed Mocks:</b> {interview_data.get('completed_interviews', 0)}  &bull;  "
            f"<b>Interview Streak:</b> {interview_data.get('streak', 0)} day(s)  &bull;  "
            f"<b>7-Day Placement Plan:</b> {_esc(int_plan_text)}",
            s_sec_sub,
        )
    )

    if interview_data.get("total_interviews", 0) == 0:
        story.append(Paragraph("No mock interviews recorded yet. Start an AI Mock Interview to generate technical, HR, and coding scores.", s_muted))
    else:
        criteria_scored = [c for c in interview_data.get("criteria_summary", []) if c.get("avg_score") is not None]
        strengths_list = sorted([c for c in criteria_scored if c["avg_score"] >= 6.5], key=lambda x: x["avg_score"], reverse=True)
        weaknesses_list = sorted([c for c in criteria_scored if c["avg_score"] < 6.5], key=lambda x: x["avg_score"])
        weak_topics = interview_data.get("weak_topics", [])

        strength_html = (
            "<br/>".join(f"&bull; <b>{_esc(c['label'])}:</b> {c['avg_score']}/10" for c in strengths_list[:4])
            if strengths_list
            else "<i>No criteria averaging 6.5+ yet — keep practicing!</i>"
        )
        weak_parts = []
        for wt in weak_topics[:3]:
            weak_parts.append(f"&bull; <b>Topic &mdash; {_esc(wt['topic'])}:</b> {wt['avg_score']}/10")
        for c in weaknesses_list[:3]:
            weak_parts.append(f"&bull; <b>{_esc(c['label'])}:</b> {c['avg_score']}/10")
        weak_html = "<br/>".join(weak_parts) if weak_parts else "<i>No major weaknesses flagged yet.</i>"

        sw_tbl = Table(
            [
                [Paragraph("Interview Strengths", s_tbl_hdr), Paragraph("Weaknesses &amp; Focus Areas", s_tbl_hdr)],
                [Paragraph(strength_html, s_tbl_cell), Paragraph(weak_html, s_tbl_cell)],
            ],
            colWidths=[usable_w / 2.0, usable_w / 2.0],
        )
        sw_tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (0, 0), EMERALD),
                    ("BACKGROUND", (1, 0), (1, 0), ROSE),
                    ("BACKGROUND", (0, 1), (-1, 1), WHITE),
                    ("GRID", (0, 0), (-1, -1), 0.5, BORDER),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 9),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 9),
                    ("TOPPADDING", (0, 0), (-1, -1), 7),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                ]
            )
        )
        story.append(sw_tbl)

    story.append(Spacer(1, 6))

    # =====================================================================
    # SECTION 3: PERSONALIZED IMPROVEMENT RECOMMENDATIONS
    # =====================================================================
    story.append(Paragraph("3. Personalized Improvement Recommendations", s_sec))
    story.append(HRFlowable(width="100%", thickness=1, color=colors.HexColor("#7c3aed"), spaceAfter=7))

    rec = english_data.get("next_recommendation")
    if rec:
        story.append(Paragraph(f"<b>Next Recommended Focus:</b> {_esc(rec.get('title'))} &mdash; {_esc(rec.get('reason'))}", s_body))
        story.append(Spacer(1, 5))

    tips = english_data.get("suggestions", [])
    if tips:
        for t in tips[:4]:
            story.append(Paragraph(f"&bull; <b>[{_esc(t.get('track'))}]</b> {_esc(t.get('text'))}", s_body))
    elif interview_data.get("weak_topics"):
        for wt in interview_data["weak_topics"][:3]:
            story.append(Paragraph(f"&bull; Revise <b>{_esc(wt['topic'])}</b> (current average: {wt['avg_score']}/10) and retry a mock question.", s_body))
    else:
        story.append(Paragraph("Complete an AI-evaluated English or Interview session to receive personalized recommendations.", s_muted))

    story.append(Spacer(1, 6))

    # =====================================================================
    # SECTION 4: ACHIEVEMENTS & REWARDS
    # =====================================================================
    story.append(Paragraph("4. Achievements &amp; Rewards", s_sec))
    story.append(HRFlowable(width="100%", thickness=1, color=AMBER, spaceAfter=7))

    level = achievements_data.get("level", {})
    story.append(
        Paragraph(
            f"<b>Current Level:</b> {_esc(level.get('number', 'Level 1'))}: {_esc(level.get('name', 'Starter'))}  &bull;  "
            f"<b>Total XP:</b> {achievements_data.get('earned_xp', 0)} XP  &bull;  "
            f"<b>Badges Unlocked:</b> {achievements_data.get('unlocked_count', 0)} / {achievements_data.get('total_badges', 12)} "
            f"({achievements_data.get('completion_pct', 0)}%)",
            s_body,
        )
    )
    story.append(Spacer(1, 6))

    unlocked_badges = [b for b in achievements_data.get("badges", []) if b.get("unlocked")]
    if unlocked_badges:
        b_rows = [[
            Paragraph("Badge", s_tbl_hdr),
            Paragraph("Category", s_tbl_hdr),
            Paragraph("XP", s_tbl_hdr),
            Paragraph("Earned Date", s_tbl_hdr),
        ]]
        for b in unlocked_badges:
            b_rows.append([
                Paragraph(f"<b>{_esc(b['title'])}</b>", s_tbl_cell),
                Paragraph(_esc(b["category"]), s_tbl_cell),
                Paragraph(f"+{b['xp']}", s_tbl_cell),
                Paragraph(_esc(b.get("earned_date") or "—"), s_tbl_cell),
            ])
        b_tbl = Table(b_rows, colWidths=[2.3 * inch, 1.55 * inch, 0.75 * inch, usable_w - 4.6 * inch])
        b_tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), AMBER),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, LIGHT_BG]),
                    ("GRID", (0, 0), (-1, -1), 0.4, BORDER),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 7),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                    ("TOPPADDING", (0, 0), (-1, -1), 5.5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5.5),
                ]
            )
        )
        story.append(b_tbl)
    else:
        story.append(Paragraph("No achievement badges unlocked yet. Complete your first practice session or mock interview to earn your first badge!", s_muted))

    doc.build(story, onFirstPage=_draw_footer, onLaterPages=_draw_footer)
    buf.seek(0)
    return buf.getvalue()
