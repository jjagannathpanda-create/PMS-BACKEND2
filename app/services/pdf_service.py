from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.models.invoice import Invoice
from app.models.refund import SalesRefund


def build_invoice_pdf(invoice: Invoice) -> BytesIO:
    """Render an A4 pharmacy sales invoice PDF using ReportLab."""
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=f"Invoice {invoice.invoice_number}",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "InvoiceTitle",
        parent=styles["Heading1"],
        fontSize=18,
        textColor=colors.HexColor("#065F46"),
        spaceAfter=4,
    )
    muted_style = ParagraphStyle(
        "Muted",
        parent=styles["Normal"],
        fontSize=9,
        textColor=colors.HexColor("#4B5563"),
        leading=13,
    )
    normal_style = ParagraphStyle(
        "Body",
        parent=styles["Normal"],
        fontSize=9,
        leading=12,
    )
    right_bold_style = ParagraphStyle(
        "RightBold",
        parent=styles["Normal"],
        fontSize=10,
        alignment=2,
        fontName="Helvetica-Bold",
    )

    elements = [
        Paragraph("PharmaCore MS — Tax Invoice", title_style),
        Paragraph(
            f"<b>Invoice No:</b> {escape(invoice.invoice_number)} &nbsp;&nbsp;|&nbsp;&nbsp; "
            f"<b>Date:</b> {escape(invoice.created_at.strftime('%Y-%m-%d %H:%M'))} &nbsp;&nbsp;|&nbsp;&nbsp; "
            f"<b>Payment:</b> {escape(invoice.payment_method.value.upper())}",
            muted_style,
        ),
        Spacer(1, 6 * mm),
    ]

    meta_table = Table(
        [
            [
                Paragraph(f"<b>Customer:</b> {escape(invoice.customer_name)}", normal_style),
                Paragraph(f"<b>Pharmacist:</b> {escape(invoice.pharmacist.name)}", normal_style),
            ],
            [
                Paragraph(
                    f"<b>Phone:</b> {escape(invoice.customer_phone or 'N/A')}",
                    normal_style,
                ),
                Paragraph("", normal_style),
            ],
        ],
        colWidths=[95 * mm, 83 * mm],
    )
    meta_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F3F4F6")),
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#D1D5DB")),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    elements.extend([meta_table, Spacer(1, 6 * mm)])

    table_rows: list[list[object]] = [
        ["#", "Medicine (SKU)", "Batch", "Expiry", "Qty", "Rate", "Tax", "Total"],
    ]
    for idx, line in enumerate(invoice.items, start=1):
        table_rows.append(
            [
                str(idx),
                Paragraph(f"{escape(line.item.name)}<br/><font size='7' color='#6B7280'>{escape(line.item.sku)} ({escape(line.item.unit)})</font>", normal_style),
                escape(line.batch.batch_number),
                line.batch.expiry_date.isoformat(),
                str(line.quantity),
                f"Rs. {line.unit_price:.2f}",
                f"Rs. {line.tax_amount:.2f}",
                f"Rs. {line.line_total:.2f}",
            ]
        )

    line_table = Table(
        table_rows,
        colWidths=[8 * mm, 58 * mm, 24 * mm, 22 * mm, 12 * mm, 18 * mm, 16 * mm, 20 * mm],
        repeatRows=1,
    )
    line_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#059669")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#D1D5DB")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ALIGN", (0, 0), (0, -1), "CENTER"),
                ("ALIGN", (4, 1), (-1, -1), "RIGHT"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    elements.extend([line_table, Spacer(1, 6 * mm)])

    summary_table = Table(
        [
            ["Subtotal:", f"Rs. {invoice.subtotal:.2f}"],
            ["Tax Total:", f"Rs. {invoice.tax_total:.2f}"],
            ["Discount:", f"- Rs. {invoice.discount:.2f}"],
            [Paragraph("Grand Total:", right_bold_style), Paragraph(f"Rs. {invoice.grand_total:.2f}", right_bold_style)],
        ],
        colWidths=[142 * mm, 36 * mm],
    )
    summary_table.setStyle(
        TableStyle(
            [
                ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
                ("FONTSIZE", (0, 0), (-1, -1), 9.5),
                ("LINEABOVE", (0, 3), (-1, 3), 0.8, colors.HexColor("#065F46")),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    elements.extend(
        [
            summary_table,
            Spacer(1, 10 * mm),
            Paragraph("Thank you for choosing PharmaCore MS. Medicines sold with FEFO batch tracking.", muted_style),
        ]
    )

    doc.build(elements)
    buffer.seek(0)
    return buffer


def build_refund_pdf(refund: SalesRefund) -> BytesIO:
    """Render an A4 sales refund bill PDF showing only returned items and refunded amounts."""
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=f"Refund Bill {refund.refund_number}",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "RefundTitle",
        parent=styles["Heading1"],
        fontSize=18,
        textColor=colors.HexColor("#991B1B"),
        spaceAfter=4,
    )
    muted_style = ParagraphStyle(
        "RefundMuted",
        parent=styles["Normal"],
        fontSize=9,
        textColor=colors.HexColor("#4B5563"),
        leading=13,
    )
    normal_style = ParagraphStyle(
        "RefundBody",
        parent=styles["Normal"],
        fontSize=9,
        leading=12,
    )
    right_bold_style = ParagraphStyle(
        "RefundRightBold",
        parent=styles["Normal"],
        fontSize=10,
        alignment=2,
        fontName="Helvetica-Bold",
        textColor=colors.HexColor("#991B1B"),
    )

    elements = [
        Paragraph("PharmaCore MS — Sales Refund Bill", title_style),
        Paragraph(
            f"<b>Refund No:</b> {escape(refund.refund_number)} &nbsp;&nbsp;|&nbsp;&nbsp; "
            f"<b>Date:</b> {escape(refund.created_at.strftime('%Y-%m-%d %H:%M'))} &nbsp;&nbsp;|&nbsp;&nbsp; "
            f"<b>Refund Method:</b> {escape(refund.payment_method.value.upper())}",
            muted_style,
        ),
        Spacer(1, 6 * mm),
    ]

    meta_table = Table(
        [
            [
                Paragraph(f"<b>Customer:</b> {escape(refund.invoice.customer_name)}", normal_style),
                Paragraph(f"<b>Processed By:</b> {escape(refund.processor.name)}", normal_style),
            ],
            [
                Paragraph(f"<b>Original Invoice:</b> {escape(refund.invoice.invoice_number)}", normal_style),
                Paragraph(f"<b>Reason:</b> {escape(refund.reason)}", normal_style),
            ],
        ],
        colWidths=[90 * mm, 88 * mm],
    )
    meta_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#FEF2F2")),
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#FECACA")),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    elements.extend([meta_table, Spacer(1, 6 * mm)])

    table_rows: list[list[object]] = [
        ["#", "Returned Medicine (SKU)", "Batch", "Expiry", "Qty", "Restock", "Rate", "Tax", "Refunded"],
    ]
    for idx, line in enumerate(refund.items, start=1):
        table_rows.append(
            [
                str(idx),
                Paragraph(
                    f"{escape(line.item.name)}<br/><font size='7' color='#6B7280'>{escape(line.item.sku)} ({escape(line.item.unit)})</font>",
                    normal_style,
                ),
                escape(line.batch.batch_number),
                line.batch.expiry_date.isoformat(),
                str(line.quantity),
                "Yes" if line.restocked else "No",
                f"Rs. {line.unit_price:.2f}",
                f"Rs. {line.tax_amount:.2f}",
                f"Rs. {line.line_total:.2f}",
            ]
        )

    line_table = Table(
        table_rows,
        colWidths=[8 * mm, 50 * mm, 22 * mm, 20 * mm, 12 * mm, 14 * mm, 17 * mm, 16 * mm, 19 * mm],
        repeatRows=1,
    )
    line_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#B91C1C")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#D1D5DB")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ALIGN", (0, 0), (0, -1), "CENTER"),
                ("ALIGN", (4, 1), (4, -1), "RIGHT"),
                ("ALIGN", (5, 1), (5, -1), "CENTER"),
                ("ALIGN", (6, 1), (-1, -1), "RIGHT"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    elements.extend([line_table, Spacer(1, 6 * mm)])

    summary_rows: list[list[object]] = [
        [
            Paragraph("Total Refunded:", right_bold_style),
            Paragraph(f"Rs. {refund.refund_total:.2f}", right_bold_style),
        ]
    ]

    summary_table = Table(summary_rows, colWidths=[142 * mm, 36 * mm])
    summary_table.setStyle(
        TableStyle(
            [
                ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
                ("FONTSIZE", (0, 0), (-1, -1), 10),
                ("LINEABOVE", (0, 0), (-1, 0), 0.8, colors.HexColor("#991B1B")),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elements.extend(
        [
            summary_table,
            Spacer(1, 10 * mm),
            Paragraph("Sales Refund Receipt — PharmaCore MS.", muted_style),
        ]
    )

    doc.build(elements)
    buffer.seek(0)
    return buffer
