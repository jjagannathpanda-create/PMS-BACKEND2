from collections import defaultdict
from datetime import date
from decimal import Decimal
from io import BytesIO
from uuid import uuid4
from xml.sax.saxutils import escape

from fastapi import HTTPException, UploadFile, status
from openpyxl import Workbook
from pydantic import ValidationError
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.models.goods_receipt import GoodsReceipt, GoodsReceiptItem
from app.models.import_log import ImportType
from app.models.item import Item
from app.models.purchase_order import (
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseOrderStatus,
)
from app.models.requisition import PurchaseRequisition, RequisitionStatus
from app.models.user import User
from app.models.vendor import Vendor
from app.schemas.purchase_order import (
    POCreateRequest,
    POImportRow,
    POItemResponse,
    POLineInput,
    POResponse,
    POUpdateRequest,
    VendorLastPriceInfo,
)
from app.schemas.stock import ExcelImportSummary, ImportRowError
from app.services.billing_utils import round_money
from app.services.excel_service import (
    _format_pydantic_error,
    _normalize_excel_date,
    _read_excel_rows,
    _save_import_log,
    _style_header_and_widths,
    build_xlsx_template,
    sanitize_excel_cell,
)

PO_HEADERS = [
    "po_reference",
    "vendor_code",
    "sku",
    "ordered_qty",
    "expected_unit_cost",
    "expected_date",
    "notes",
]
PO_SAMPLE = [
    "PO-DRAFT-1",
    "VEN-001",
    "MED-1001",
    100,
    24.50,
    "2026-12-20",
    "Monthly stock order",
]


def _next_po_number() -> str:
    return f"PO-{date.today().strftime('%Y%m%d')}-{uuid4().hex[:6].upper()}"


def _fetch_items_map(db: Session, item_ids: list[int]) -> dict[int, Item]:
    items = db.execute(select(Item).where(Item.id.in_(item_ids))).scalars().all()
    items_map = {item.id: item for item in items}
    missing = [item_id for item_id in item_ids if item_id not in items_map]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Medicine(s) not found: {', '.join(str(i) for i in missing)}",
        )
    return items_map


def get_po_or_404(db: Session, po_id: int) -> PurchaseOrder:
    """Load a Purchase Order with vendor, requisition, creator, and line items."""
    stmt = (
        select(PurchaseOrder)
        .options(
            joinedload(PurchaseOrder.vendor),
            joinedload(PurchaseOrder.requisition),
            joinedload(PurchaseOrder.creator),
            selectinload(PurchaseOrder.items).joinedload(PurchaseOrderItem.item),
        )
        .where(PurchaseOrder.id == po_id)
    )
    po = db.execute(stmt).scalar_one_or_none()
    if po is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Purchase Order not found")
    return po


def to_po_response(po: PurchaseOrder) -> POResponse:
    return POResponse(
        id=po.id,
        po_number=po.po_number,
        vendor_id=po.vendor_id,
        vendor_code=po.vendor.code,
        vendor_name=po.vendor.name,
        requisition_id=po.requisition_id,
        pr_number=po.requisition.pr_number if po.requisition else None,
        created_by=po.created_by,
        created_by_name=po.creator.name,
        status=po.status,
        expected_date=po.expected_date,
        notes=po.notes,
        total_amount=po.total_amount,
        created_at=po.created_at,
        updated_at=po.updated_at,
        items=[
            POItemResponse(
                id=line.id,
                item_id=line.item_id,
                sku=line.item.sku,
                item_name=line.item.name,
                unit=line.item.unit,
                ordered_qty=line.ordered_qty,
                received_qty=line.received_qty,
                pending_qty=max(0, line.ordered_qty - line.received_qty),
                expected_unit_cost=line.expected_unit_cost,
                line_total=line.line_total,
            )
            for line in po.items
        ],
    )


def list_pos(
    db: Session,
    status_filter: PurchaseOrderStatus | None = None,
    q: str | None = None,
) -> list[POResponse]:
    stmt = (
        select(PurchaseOrder)
        .join(Vendor, PurchaseOrder.vendor_id == Vendor.id)
        .options(
            joinedload(PurchaseOrder.vendor),
            joinedload(PurchaseOrder.requisition),
            joinedload(PurchaseOrder.creator),
            selectinload(PurchaseOrder.items).joinedload(PurchaseOrderItem.item),
        )
        .order_by(PurchaseOrder.created_at.desc(), PurchaseOrder.id.desc())
    )
    if status_filter is not None:
        stmt = stmt.where(PurchaseOrder.status == status_filter)
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                PurchaseOrder.po_number.ilike(pattern),
                Vendor.name.ilike(pattern),
                Vendor.code.ilike(pattern),
            )
        )
    pos = db.execute(stmt).scalars().all()
    return [to_po_response(po) for po in pos]


def get_vendor_last_prices(db: Session, vendor_id: int) -> dict[int, VendorLastPriceInfo]:
    """Return the latest GRN (or fallback non-cancelled PO) unit cost per medicine for a vendor."""
    vendor = db.get(Vendor, vendor_id)
    if vendor is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vendor not found")

    prices: dict[int, VendorLastPriceInfo] = {}

    grn_rows = db.execute(
        select(
            GoodsReceiptItem.item_id,
            GoodsReceiptItem.unit_cost,
            GoodsReceipt.grn_number,
            GoodsReceipt.received_date,
        )
        .join(GoodsReceipt, GoodsReceiptItem.grn_id == GoodsReceipt.id)
        .where(
            GoodsReceipt.vendor_id == vendor_id,
            GoodsReceiptItem.unit_cost > 0,
        )
        .order_by(
            GoodsReceipt.received_date.desc(),
            GoodsReceipt.created_at.desc(),
            GoodsReceiptItem.id.desc(),
        )
    ).all()

    for item_id, unit_cost, grn_number, received_date in grn_rows:
        if item_id not in prices:
            prices[item_id] = VendorLastPriceInfo(
                unit_cost=round_money(unit_cost),
                source="grn",
                reference=grn_number,
                recorded_date=received_date,
            )

    po_rows = db.execute(
        select(
            PurchaseOrderItem.item_id,
            PurchaseOrderItem.expected_unit_cost,
            PurchaseOrder.po_number,
            PurchaseOrder.created_at,
        )
        .join(PurchaseOrder, PurchaseOrderItem.purchase_order_id == PurchaseOrder.id)
        .where(
            PurchaseOrder.vendor_id == vendor_id,
            PurchaseOrder.status != PurchaseOrderStatus.CANCELLED,
            PurchaseOrderItem.expected_unit_cost > 0,
        )
        .order_by(
            PurchaseOrder.created_at.desc(),
            PurchaseOrderItem.id.desc(),
        )
    ).all()

    for item_id, expected_unit_cost, po_number, created_at in po_rows:
        if item_id not in prices:
            prices[item_id] = VendorLastPriceInfo(
                unit_cost=round_money(expected_unit_cost),
                source="po",
                reference=po_number,
                recorded_date=created_at.date(),
            )

    return prices


def _recalculate_po_total(po: PurchaseOrder) -> None:
    total = Decimal("0.00")
    for line in po.items:
        line.line_total = round_money(Decimal(line.ordered_qty) * line.expected_unit_cost)
        total += line.line_total
    po.total_amount = round_money(total)


def create_po(db: Session, payload: POCreateRequest, current_user: User) -> POResponse:
    vendor = db.get(Vendor, payload.vendor_id)
    if vendor is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vendor not found")
    if not vendor.is_active:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Vendor is inactive")

    pr: PurchaseRequisition | None = None
    if payload.requisition_id is not None:
        pr = db.get(PurchaseRequisition, payload.requisition_id)
        if pr is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Purchase Requisition not found",
            )
        if pr.status != RequisitionStatus.APPROVED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Only approved Purchase Requisitions can be converted into a Purchase Order",
            )

    _fetch_items_map(db, [line.item_id for line in payload.items])

    po = PurchaseOrder(
        po_number=_next_po_number(),
        vendor_id=vendor.id,
        requisition_id=pr.id if pr else None,
        created_by=current_user.id,
        status=payload.status,
        expected_date=payload.expected_date,
        notes=payload.notes,
        items=[
            PurchaseOrderItem(
                item_id=line.item_id,
                ordered_qty=line.ordered_qty,
                received_qty=0,
                expected_unit_cost=round_money(line.expected_unit_cost),
                line_total=round_money(Decimal(line.ordered_qty) * line.expected_unit_cost),
            )
            for line in payload.items
        ],
    )
    _recalculate_po_total(po)
    db.add(po)
    if pr is not None:
        pr.status = RequisitionStatus.CONVERTED
    db.commit()
    return to_po_response(get_po_or_404(db, po.id))


def update_po(db: Session, po_id: int, payload: POUpdateRequest) -> POResponse:
    po = get_po_or_404(db, po_id)
    has_receipts = any(line.received_qty > 0 for line in po.items)

    if po.status in (
        PurchaseOrderStatus.COMPLETED,
        PurchaseOrderStatus.SHORT_CLOSED,
        PurchaseOrderStatus.CANCELLED,
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Completed, short-closed, or cancelled Purchase Orders cannot be edited",
        )

    if payload.items is not None or (
        "vendor_id" in payload.model_fields_set and payload.vendor_id != po.vendor_id
    ):
        if has_receipts:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot change vendor or items after goods have already been received",
            )

    if "vendor_id" in payload.model_fields_set and payload.vendor_id is not None:
        vendor = db.get(Vendor, payload.vendor_id)
        if vendor is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vendor not found")
        if not vendor.is_active:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Vendor is inactive")
        po.vendor_id = vendor.id

    if "expected_date" in payload.model_fields_set:
        po.expected_date = payload.expected_date
    if "notes" in payload.model_fields_set:
        po.notes = payload.notes

    if "status" in payload.model_fields_set and payload.status is not None:
        if payload.status == PurchaseOrderStatus.CANCELLED and has_receipts:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot cancel a Purchase Order that already has received stock; use Close (Short Supply) instead",
            )
        if payload.status in (PurchaseOrderStatus.PARTIALLY_RECEIVED, PurchaseOrderStatus.COMPLETED):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Receipt statuses are updated automatically when GRNs are recorded",
            )
        po.status = payload.status

    if payload.items is not None:
        _fetch_items_map(db, [line.item_id for line in payload.items])
        po.items.clear()
        db.flush()
        for line in payload.items:
            po.items.append(
                PurchaseOrderItem(
                    item_id=line.item_id,
                    ordered_qty=line.ordered_qty,
                    received_qty=0,
                    expected_unit_cost=round_money(line.expected_unit_cost),
                    line_total=round_money(Decimal(line.ordered_qty) * line.expected_unit_cost),
                )
            )
        _recalculate_po_total(po)

    db.commit()
    return to_po_response(get_po_or_404(db, po.id))


def mark_po_sent(db: Session, po_id: int) -> POResponse:
    po = get_po_or_404(db, po_id)
    if po.status != PurchaseOrderStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only draft Purchase Orders can be marked as Sent to Vendor",
        )
    po.status = PurchaseOrderStatus.SENT
    db.commit()
    return to_po_response(get_po_or_404(db, po.id))


def close_po_short(db: Session, po_id: int) -> POResponse:
    po = get_po_or_404(db, po_id)
    if po.status != PurchaseOrderStatus.PARTIALLY_RECEIVED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only partially received Purchase Orders can be short-closed",
        )
    po.status = PurchaseOrderStatus.SHORT_CLOSED
    db.commit()
    return to_po_response(get_po_or_404(db, po.id))


def delete_po(db: Session, po_id: int) -> None:
    po = get_po_or_404(db, po_id)
    has_grns = (
        db.execute(
            select(GoodsReceipt.id).where(GoodsReceipt.purchase_order_id == po_id).limit(1)
        ).scalar_one_or_none()
        is not None
    )
    if has_grns or any(line.received_qty > 0 for line in po.items) or po.status not in (
        PurchaseOrderStatus.DRAFT,
        PurchaseOrderStatus.CANCELLED,
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only draft or cancelled Purchase Orders with no Goods Receipts can be deleted",
        )
    if po.requisition_id is not None:
        pr = db.get(PurchaseRequisition, po.requisition_id)
        if pr is not None and pr.status == RequisitionStatus.CONVERTED:
            pr.status = RequisitionStatus.APPROVED
    db.delete(po)
    db.commit()


def build_po_template_xlsx() -> BytesIO:
    return build_xlsx_template("PurchaseOrders", PO_HEADERS, PO_SAMPLE)


def export_po_xlsx(db: Session, po_id: int) -> tuple[str, BytesIO]:
    """Export a vendor-ready Purchase Order .xlsx workbook."""
    po = get_po_or_404(db, po_id)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "PurchaseOrder"

    sheet.append(["Purchase Order", sanitize_excel_cell(po.po_number), "Status", po.status.value])
    sheet.append(
        [
            "Vendor",
            sanitize_excel_cell(f"{po.vendor.name} ({po.vendor.code})"),
            "Expected Date",
            po.expected_date.isoformat() if po.expected_date else "",
        ]
    )
    if po.pr_number if hasattr(po, "pr_number") else po.requisition:
        sheet.append(["PR Reference", sanitize_excel_cell(po.requisition.pr_number)])
    sheet.append([])

    headers = [
        "sku",
        "medicine",
        "unit",
        "ordered_qty",
        "received_qty",
        "pending_qty",
        "expected_unit_cost",
        "line_total",
    ]
    sheet.append(headers)
    for line in po.items:
        sheet.append(
            [
                sanitize_excel_cell(line.item.sku),
                sanitize_excel_cell(line.item.name),
                sanitize_excel_cell(line.item.unit),
                line.ordered_qty,
                line.received_qty,
                max(0, line.ordered_qty - line.received_qty),
                float(line.expected_unit_cost),
                float(line.line_total),
            ]
        )
    sheet.append(["", "", "", "", "", "", "Total Est.", float(po.total_amount)])
    _style_header_and_widths(sheet, len(headers))

    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return f"{po.po_number}.xlsx", output


def build_po_pdf(po: PurchaseOrder) -> BytesIO:
    """Render an A4 Purchase Order PDF to send to a Vendor."""
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=f"Purchase Order {po.po_number}",
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "POTitle",
        parent=styles["Heading1"],
        fontSize=18,
        textColor=colors.HexColor("#065F46"),
        spaceAfter=4,
    )
    muted_style = ParagraphStyle(
        "POMuted",
        parent=styles["Normal"],
        fontSize=9,
        textColor=colors.HexColor("#4B5563"),
        leading=13,
    )
    normal_style = ParagraphStyle(
        "POBody",
        parent=styles["Normal"],
        fontSize=9,
        leading=12,
    )

    elements = [
        Paragraph("PharmaCore MS — Purchase Order", title_style),
        Paragraph(
            f"<b>PO No:</b> {escape(po.po_number)} &nbsp;&nbsp;|&nbsp;&nbsp; "
            f"<b>Date:</b> {escape(po.created_at.strftime('%Y-%m-%d'))} &nbsp;&nbsp;|&nbsp;&nbsp; "
            f"<b>Status:</b> {escape(po.status.value.upper())}",
            muted_style,
        ),
        Spacer(1, 6 * mm),
    ]

    meta_table = Table(
        [
            [
                Paragraph(
                    f"<b>Vendor:</b> {escape(po.vendor.name)} ({escape(po.vendor.code)})",
                    normal_style,
                ),
                Paragraph(
                    f"<b>Expected Delivery:</b> {escape(po.expected_date.isoformat() if po.expected_date else 'N/A')}",
                    normal_style,
                ),
            ],
            [
                Paragraph(
                    f"<b>Phone / GSTIN:</b> {escape(po.vendor.phone or 'N/A')} / {escape(po.vendor.gstin or 'N/A')}",
                    normal_style,
                ),
                Paragraph(
                    f"<b>PR Ref:</b> {escape(po.requisition.pr_number if po.requisition else 'Direct PO')}",
                    normal_style,
                ),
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
        ["#", "Medicine (SKU)", "Unit", "Ordered Qty", "Est. Unit Cost", "Est. Total"],
    ]
    for idx, line in enumerate(po.items, start=1):
        table_rows.append(
            [
                str(idx),
                Paragraph(
                    f"{escape(line.item.name)}<br/><font size='7' color='#6B7280'>{escape(line.item.sku)}</font>",
                    normal_style,
                ),
                escape(line.item.unit),
                str(line.ordered_qty),
                f"Rs. {line.expected_unit_cost:.2f}",
                f"Rs. {line.line_total:.2f}",
            ]
        )
    table_rows.append(["", "", "", "", "Total Est.", f"Rs. {po.total_amount:.2f}"])

    line_table = Table(
        table_rows,
        colWidths=[10 * mm, 76 * mm, 22 * mm, 24 * mm, 24 * mm, 22 * mm],
        repeatRows=1,
    )
    line_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#065F46")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("GRID", (0, 0), (-1, -2), 0.4, colors.HexColor("#D1D5DB")),
                ("ALIGN", (3, 1), (-1, -1), "RIGHT"),
                ("FONTNAME", (4, -1), (-1, -1), "Helvetica-Bold"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    elements.append(line_table)
    if po.notes:
        elements.extend([Spacer(1, 5 * mm), Paragraph(f"<b>Notes:</b> {escape(po.notes)}", normal_style)])

    doc.build(elements)
    buffer.seek(0)
    return buffer


def process_po_import(db: Session, upload: UploadFile, current_user: User) -> ExcelImportSummary:
    """Validate a PO .xlsx sheet grouped by po_reference and create draft Purchase Orders."""
    filename, rows = _read_excel_rows(
        upload,
        required_headers=["po_reference", "vendor_code", "sku", "ordered_qty"],
    )
    errors: list[ImportRowError] = []
    grouped: dict[str, list[tuple[int, POImportRow, Vendor, Item]]] = defaultdict(list)

    for row_num, raw_row in rows:
        raw_sku = str(raw_row.get("sku")).strip() if raw_row.get("sku") is not None else None
        normalized = dict(raw_row)
        normalized["expected_date"] = _normalize_excel_date(raw_row.get("expected_date"))
        try:
            parsed = POImportRow.model_validate(normalized)
        except ValidationError as exc:
            errors.append(ImportRowError(row=row_num, sku=raw_sku, error=_format_pydantic_error(exc)))
            continue

        vendor = db.execute(select(Vendor).where(Vendor.code == parsed.vendor_code)).scalar_one_or_none()
        if vendor is None:
            errors.append(
                ImportRowError(
                    row=row_num,
                    sku=parsed.sku,
                    error=f"Vendor code '{parsed.vendor_code}' not found",
                )
            )
            continue
        if not vendor.is_active:
            errors.append(
                ImportRowError(
                    row=row_num,
                    sku=parsed.sku,
                    error=f"Vendor '{vendor.name}' is inactive",
                )
            )
            continue

        item = db.execute(select(Item).where(Item.sku == parsed.sku)).scalar_one_or_none()
        if item is None:
            errors.append(ImportRowError(row=row_num, sku=parsed.sku, error=f"SKU '{parsed.sku}' not found"))
            continue

        grouped[parsed.po_reference].append((row_num, parsed, vendor, item))

    inserted = 0
    for po_ref, entries in grouped.items():
        vendors_in_group = {entry[2].id for entry in entries}
        if len(vendors_in_group) > 1:
            for row_num, parsed, _, _ in entries:
                errors.append(
                    ImportRowError(
                        row=row_num,
                        sku=parsed.sku,
                        error=f"po_reference '{po_ref}' cannot mix multiple vendors",
                    )
                )
            continue

        seen_items: set[int] = set()
        po_lines: list[POLineInput] = []
        dup_found = False
        for row_num, parsed, _, item in entries:
            if item.id in seen_items:
                errors.append(
                    ImportRowError(
                        row=row_num,
                        sku=parsed.sku,
                        error=f"Duplicate SKU '{parsed.sku}' in PO '{po_ref}'",
                    )
                )
                dup_found = True
                continue
            seen_items.add(item.id)
            po_lines.append(
                POLineInput(
                    item_id=item.id,
                    ordered_qty=parsed.ordered_qty,
                    expected_unit_cost=parsed.expected_unit_cost,
                )
            )

        if dup_found or not po_lines:
            continue

        first_parsed = entries[0][1]
        vendor = entries[0][2]
        create_po(
            db,
            POCreateRequest(
                vendor_id=vendor.id,
                expected_date=first_parsed.expected_date,
                notes=first_parsed.notes or f"Imported ({po_ref}) from {filename}",
                status=PurchaseOrderStatus.DRAFT,
                items=po_lines,
            ),
            current_user,
        )
        inserted += len(po_lines)

    return _save_import_log(
        db=db,
        user=current_user,
        import_type=ImportType.PURCHASE_ORDER,
        filename=filename,
        total_rows=len(rows),
        inserted=inserted,
        updated=0,
        errors=errors,
    )
