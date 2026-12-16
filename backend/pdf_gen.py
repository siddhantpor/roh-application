"""Builds the community service hours certificate as a PDF"""
import io
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    Image,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

import utils

ORGANIZATION_STATEMENT = (
    "Rays Of Hope (ROH) is a 501c3 nonprofit youth community service organization. "
    "Rays of Hope, Inc., is a youth-led organization that stands on a strong "
    "foundation of Leadership, Advocacy and Service. Rays of Hope has stood with "
    "legislators, educators, and community leaders to champion causes that impact "
    "equality, social justice, and economic opportunity for all. Rays of Hope has "
    "championed many causes that impact the work of ending food insecurity and homelessness"
    " as well as advancing literacy, cultural empowerment, diversity, equity, inclusion, "
    "voter registration and many others. Our organization strives to service marginalized "
    "communities with projects such as: advocacy focused on food insecurity within schools, "
    "feeding and clothing the homeless, hosting voter registration drives, school supply/bookbag drives, "
    "beach and park clean-ups, creating winter gear bags for 150 displaced families over the winter "
    "months and promoting literacy by creating and maintaining 2 Little Free Libraries in low "
    "performing areas, just to name a few. Our vision is to create service and leadership development "
    "opportunities for youth thereby empowering them to be caring, productive and engaged members "
    "of the community. This has been accomplished through their participation in planning outreach "
    "projects as well as participating in learning opportunities that educate them on the basics of "
    "public speaking, public service and organizational development."
)

CONTACT_EMAIL = "contact@raysofhopeinc.org"

IMAGES_DIR = Path(__file__).resolve().parent.parent / "frontend" / "static" / "images"
LOGO_PATH = IMAGES_DIR / "logo.png"
SIGNATURE_PATH = IMAGES_DIR / "director_signature.png"

PAGE_WIDTH, PAGE_HEIGHT = letter
MARGIN = 0.6 * inch


def _build_hours_pdf(member_name, attendance):
    """Return a buffer holding the certificate for a member's approved hours."""
    issue_date = utils.today()
    buffer = io.BytesIO()

    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        leftMargin=MARGIN,
        rightMargin=MARGIN,
        topMargin=1.45 * inch,  # leave room for the branded header
        bottomMargin=0.6 * inch,
        title="Community Service Hours Confirmation",
        author="Rays of Hope",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "CertificateTitle",
        parent=styles["Heading2"],
        alignment=TA_CENTER,
        fontName="Helvetica-Bold",
        fontSize=14,
        leading=18,
        spaceAfter=20,
    )

    body_style = ParagraphStyle(
        "CertificateBody",
        parent=styles["BodyText"],
        fontSize=10,
        leading=15,
        spaceAfter=12,
    )

    intro_style = ParagraphStyle(
        "MemberIntro",
        parent=body_style,
        alignment=TA_CENTER,
        spaceBefore=14,
        spaceAfter=14,
    )

    cell_style = ParagraphStyle(
        "TableCell",
        parent=styles["BodyText"],
        alignment=TA_CENTER,
        fontSize=8.5,
        leading=11,
    )
    header_style = ParagraphStyle(
        "TableHeader",
        parent=cell_style,
        fontName="Helvetica-Bold",
    )

    story = []

    story.append(Paragraph(f"{issue_date:%B} {issue_date.day}, {issue_date:%Y}", body_style))
    story.append(Paragraph("Community Service Hours Confirmation", title_style))
    story.append(Paragraph(ORGANIZATION_STATEMENT, body_style))
    story.append(Paragraph(
        f"Below is an accounting of community service hours completed by "
        f"<b><u>{_escape_pdf_text(member_name)}</u></b>.",
        intro_style,
    ))

    rows = [[
        Paragraph("Date", header_style),
        Paragraph("Community Service Project", header_style),
        Paragraph("Description", header_style),
        Paragraph("Number<br/>of Hours", header_style),
    ]]

    for event in attendance:
        rows.append([
            Paragraph(_escape_pdf_text(_format_event_date(event.get("event_date"))), cell_style),
            Paragraph(_escape_pdf_text(event.get("event_title") or ""), cell_style),
            Paragraph(_escape_pdf_text(event.get("cert_description") or ""), cell_style),
            Paragraph(_format_hours(event.get("hours")), header_style),
        ])

    usable_width = PAGE_WIDTH - 2 * MARGIN
    column_widths = [
        0.16 * usable_width,
        0.30 * usable_width,
        0.40 * usable_width,
        0.14 * usable_width,
    ]

    table = Table(
        rows,
        colWidths=column_widths,
        repeatRows=1,
        hAlign="LEFT",
    )
    table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.8, colors.HexColor("#555555")),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F4F4F4")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (0, 0), (0, -1), "CENTER"),
        ("ALIGN", (3, 0), (3, -1), "CENTER"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))

    story.append(table)
    story.append(Spacer(1, 14))

    total_hours = sum(float(event.get("hours") or 0) for event in attendance)
    story.append(Paragraph(
        f"<b>Total approved hours: {_format_hours(total_hours)}</b>",
        body_style,
    ))

    story.append(Spacer(1, 0.2 * inch))
    story.append(Paragraph(
        "Feel free to reach out to us with any questions or concerns at "
        f"908-244-9000 and/or {CONTACT_EMAIL}.",
        body_style,
    ))

    story.append(Spacer(1, 0.2 * inch))
    story.append(Paragraph("Warmest regards,", body_style))
    story.append(Spacer(1, 0.15 * inch))
    signature = Image(
        str(SIGNATURE_PATH),
        width=1.6 * inch,
        height=0.45 * inch,
    )
    signature_cell = Table([[signature]], colWidths=[1.6 * inch])
    signature_cell.hAlign = "LEFT"
    signature_cell.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), -8),  # line the signature up with the text
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    story.append(signature_cell)

    story.append(Paragraph("Lisa Hall<br/>Rays of Hope Director", body_style))

    doc.build(story, onFirstPage=_draw_header, onLaterPages=_draw_header)
    buffer.seek(0)
    return buffer


def _draw_header(canvas, _doc):
    """Draw the logo and contact banner at the top of each page."""
    canvas.saveState()

    banner_y = PAGE_HEIGHT - 1.12 * inch
    canvas.setFillColor(colors.HexColor("#F2B544"))
    canvas.rect(
        MARGIN,
        banner_y,
        PAGE_WIDTH - 2 * MARGIN,
        0.62 * inch,
        fill=1,
        stroke=0,
    )

    canvas.setFillColor(colors.HexColor("#5F4613"))
    canvas.setFont("Helvetica-Bold", 22)
    canvas.drawCentredString(PAGE_WIDTH / 2, PAGE_HEIGHT - 0.38 * inch, "Rays of Hope")

    text_y = banner_y + 0.23 * inch
    canvas.setFont("Helvetica", 9)
    canvas.drawString(MARGIN + 0.70 * inch, text_y, "www.raysofhopeinc.org")
    canvas.drawCentredString(PAGE_WIDTH / 2, text_y, CONTACT_EMAIL)
    canvas.drawRightString(PAGE_WIDTH - MARGIN - 0.70 * inch, text_y, "(908) 244-9000")

    logo = Image(str(LOGO_PATH), width=0.95 * inch, height=0.95 * inch)
    logo.drawOn(canvas, MARGIN - 0.30 * inch, banner_y - 0.1 * inch)

    canvas.restoreState()


def _format_event_date(value):
    """Convert '2026-11-07' to '11/7/26'."""
    day = date.fromisoformat(value)
    return f"{day.month}/{day.day}/{day:%y}"


def _format_hours(value):
    """Show hours without trailing zeros, e.g. 2.0 as '2'."""
    number = float(value or 0)
    return f"{number:g}"


def _escape_pdf_text(value):
    """Escape <, > and &, which ReportLab would read as formatting tags."""
    return escape(str(value or ""))
