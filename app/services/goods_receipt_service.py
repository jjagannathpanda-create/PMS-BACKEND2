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
from app.models.item import Item, StockBatch
from app.models.purchase_order import (
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseOrderStatus,
)
from app.models.stock_event import StockEventType
from app.models.user import User
from app.models.vendor import Vendor
from app.schemas.goods_receipt import (
    GRNCreateRequest,
    GRNImportRow,
    GRNItemResponse,
    GRNLineInput,
    GRNResponse,
    GRNUpdateRequest,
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
from app.services.purchase_order_service import get_po_or_404
from app.services.stock_event_service import record_stock_event
from app.services.store_service import (
    WAREHOUSE_STORE_CODE,
    get_store_by_code,
    get_store_or_404,
)

GRN_HEADERS = [
    "vendor_code",
    "vendor_challan_no",
    "po_number",
    "store_code",
    "sku",
    "batch_number",
    "expiry_date",
    "received_qty",
    "unit_cost",
    "received_date",
    "notes",
]
GRN_SAMPLE = [
    "VEN-001",
    "CH-2026-01",
    "",
    "WAREHOUSE",
    "MED-1001",
    "B-2026-09",
    "2028-06-30",
    100,
    24.50,
    date.today().isoformat(),
    "Delivered intact",
]


def _next_grn_number() -> str:
    return f"GRN-{date.today().strftime('%Y%m%d')}-{uuid4().hex[:6].upper()}"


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


def _refresh_po_receipt_status(po: PurchaseOrder) -> None:
    if not po.items:
        return
    total_received = sum(line.received_qty for line in po.items)
    if total_received == 0:
        if po.status in (PurchaseOrderStatus.PARTIALLY_RECEIVED, PurchaseOrderStatus.COMPLETED):
            po.status = PurchaseOrderStatus.SENT
    elif all(line.received_qty >= line.ordered_qty for line in po.items):
        po.status = PurchaseOrderStatus.COMPLETED
    else:
        po.status = PurchaseOrderStatus.PARTIALLY_RECEIVED


def get_grn_or_404(db: Session, grn_id: int) -> GoodsReceipt:
    stmt = (
        select(GoodsReceipt)
        .options(
            joinedload(GoodsReceipt.store),
            joinedload(GoodsReceipt.vendor),
            joinedload(GoodsReceipt.purchase_order),
            joinedload(GoodsReceipt.receiver),
            selectinload(GoodsReceipt.items).joinedload(GoodsReceiptItem.item),
        )
        .where(GoodsReceipt.id == grn_id)
    )
    grn = db.execute(stmt).scalar_one_or_none()
    if grn is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Goods Receipt not found")
    return grn


def to_grn_response(grn: GoodsReceipt) -> GRNResponse:
    line_responses: list[GRNItemResponse] = []
    total_received = 0
    total_shortage = 0
    for line in grn.items:
        shortage = max(0, line.ordered_qty - line.received_qty) if line.ordered_qty is not None else 0
        total_received += line.received_qty
        total_shortage += shortage
        line_responses.append(
            GRNItemResponse(
                id=line.id,
                po_item_id=line.po_item_id,
                item_id=line.item_id,
                sku=line.item.sku,
                item_name=line.item.name,
                unit=line.item.unit,
                batch_id=line.batch_id,
                batch_number=line.batch_number,
                expiry_date=line.expiry_date,
                ordered_qty=line.ordered_qty,
                received_qty=line.received_qty,
                shortage_qty=shortage,
                unit_cost=line.unit_cost,
                line_total=line.line_total,
            )
        )

    return GRNResponse(
        id=grn.id,
        grn_number=grn.grn_number,
        store_id=grn.store_id,
        store_code=grn.store.code,
        store_name=grn.store.name,
        vendor_id=grn.vendor_id,
        vendor_code=grn.vendor.code,
        vendor_name=grn.vendor.name,
        purchase_order_id=grn.purchase_order_id,
        po_number=grn.purchase_order.po_number if grn.purchase_order else None,
        vendor_challan_no=grn.vendor_challan_no,
        received_by=grn.received_by,
        received_by_name=grn.receiver.name,
        received_date=grn.received_date,
        notes=grn.notes,
        total_received_qty=total_received,
        total_shortage_qty=total_shortage,
        has_shortage=total_shortage > 0,
        created_at=grn.created_at,
        updated_at=grn.updated_at,
        items=line_responses,
    )


def list_grns(db: Session, q: str | None = None) -> list[GRNResponse]:
    stmt = (
        select(GoodsReceipt)
        .join(Vendor, GoodsReceipt.vendor_id == Vendor.id)
        .outerjoin(PurchaseOrder, GoodsReceipt.purchase_order_id == PurchaseOrder.id)
        .options(
            joinedload(GoodsReceipt.store),
            joinedload(GoodsReceipt.vendor),
            joinedload(GoodsReceipt.purchase_order),
            joinedload(GoodsReceipt.receiver),
            selectinload(GoodsReceipt.items).joinedload(GoodsReceiptItem.item),
        )
        .order_by(GoodsReceipt.created_at.desc(), GoodsReceipt.id.desc())
    )
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                GoodsReceipt.grn_number.ilike(pattern),
                GoodsReceipt.vendor_challan_no.ilike(pattern),
                Vendor.name.ilike(pattern),
                Vendor.code.ilike(pattern),
                PurchaseOrder.po_number.ilike(pattern),
            )
        )
    grns = db.execute(stmt).scalars().all()
    return [to_grn_response(grn) for grn in grns]


def create_grn_in_tx(db: Session, payload: GRNCreateRequest, current_user: User) -> GoodsReceipt:
    """Create a Goods Receipt Note inside the caller's transaction (without committing)."""
    vendor = db.get(Vendor, payload.vendor_id)
    if vendor is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vendor not found")
    if not vendor.is_active:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Vendor is inactive")

    dup_challan = db.execute(
        select(GoodsReceipt).where(
            GoodsReceipt.vendor_id == vendor.id,
            GoodsReceipt.vendor_challan_no == payload.vendor_challan_no,
        )
    ).scalar_one_or_none()
    if dup_challan is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Vendor challan '{payload.vendor_challan_no}' is already recorded "
                f"under {dup_challan.grn_number}"
            ),
        )

    po: PurchaseOrder | None = None
    po_items_by_id: dict[int, PurchaseOrderItem] = {}
    po_items_by_item_id: dict[int, PurchaseOrderItem] = {}
    if payload.purchase_order_id is not None:
        po = (
            db.execute(
                select(PurchaseOrder)
                .options(selectinload(PurchaseOrder.items))
                .where(PurchaseOrder.id == payload.purchase_order_id)
                .with_for_update()
            )
            .scalar_one_or_none()
        )
        if po is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Purchase Order not found")
        if po.vendor_id != vendor.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="GRN vendor does not match the linked Purchase Order's vendor",
            )
        if po.status not in (PurchaseOrderStatus.SENT, PurchaseOrderStatus.PARTIALLY_RECEIVED):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"PO must be Sent or Partially Received to record a GRN (current: {po.status.value})",
            )
        po_items_by_id = {line.id: line for line in po.items}
        po_items_by_item_id = {line.item_id: line for line in po.items}

    items_map = _fetch_items_map(db, list({line.item_id for line in payload.items}))
    target_store = (
        get_store_or_404(db, payload.store_id)
        if payload.store_id is not None
        else get_store_by_code(db, WAREHOUSE_STORE_CODE)
    )
    grn_number = _next_grn_number()

    grn = GoodsReceipt(
        grn_number=grn_number,
        store_id=target_store.id,
        vendor_id=vendor.id,
        purchase_order_id=po.id if po else None,
        vendor_challan_no=payload.vendor_challan_no,
        received_by=current_user.id,
        received_date=payload.received_date or date.today(),
        notes=payload.notes,
    )
    db.add(grn)
    db.flush()

    for line in payload.items:
        item = items_map[line.item_id]

        linked_po_item: PurchaseOrderItem | None = None
        ordered_snapshot: int | None = None
        if po is not None:
            if line.po_item_id is not None:
                linked_po_item = po_items_by_id.get(line.po_item_id)
                if linked_po_item is None or linked_po_item.item_id != line.item_id:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Invalid PO line reference for {item.name}",
                    )
            else:
                linked_po_item = po_items_by_item_id.get(line.item_id)
                if linked_po_item is None:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Medicine '{item.name}' is not part of PO {po.po_number}",
                    )

            remaining = linked_po_item.ordered_qty - linked_po_item.received_qty
            if line.received_qty > remaining:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Received qty ({line.received_qty}) for {item.name} exceeds "
                        f"pending PO qty ({remaining})"
                    ),
                )
            ordered_snapshot = remaining
            linked_po_item.received_qty += line.received_qty

        batch = (
            db.execute(
                select(StockBatch)
                .where(
                    StockBatch.store_id == target_store.id,
                    StockBatch.item_id == line.item_id,
                    StockBatch.batch_number == line.batch_number,
                )
                .with_for_update()
            )
            .scalar_one_or_none()
        )
        if batch is None:
            before_qty = 0
            batch = StockBatch(
                store_id=target_store.id,
                item_id=line.item_id,
                batch_number=line.batch_number,
                expiry_date=line.expiry_date,
                quantity=line.received_qty,
                purchase_price=round_money(line.unit_cost),
            )
            db.add(batch)
            db.flush()
        else:
            before_qty = batch.quantity
            batch.quantity = before_qty + line.received_qty
            batch.expiry_date = line.expiry_date
            if line.unit_cost > 0:
                batch.purchase_price = round_money(line.unit_cost)

        record_stock_event(
            db,
            store_id=target_store.id,
            item_id=line.item_id,
            batch_id=batch.id,
            performed_by=current_user.id,
            event_type=StockEventType.STOCK_IN,
            quantity_delta=line.received_qty,
            quantity_before=before_qty,
            quantity_after=batch.quantity,
            reference=grn_number,
            notes=f"GRN {payload.vendor_challan_no} ({vendor.name}) -> {target_store.name}",
        )

        line_total = round_money(Decimal(line.received_qty) * line.unit_cost)
        db.add(
            GoodsReceiptItem(
                grn_id=grn.id,
                po_item_id=linked_po_item.id if linked_po_item else None,
                item_id=line.item_id,
                batch_id=batch.id,
                batch_number=line.batch_number,
                expiry_date=line.expiry_date,
                ordered_qty=ordered_snapshot,
                received_qty=line.received_qty,
                unit_cost=round_money(line.unit_cost),
                line_total=line_total,
            )
        )

    if po is not None:
        _refresh_po_receipt_status(po)

    return grn


def create_grn(db: Session, payload: GRNCreateRequest, current_user: User) -> GRNResponse:
    try:
        grn = create_grn_in_tx(db, payload, current_user)
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
    return to_grn_response(get_grn_or_404(db, grn.id))


def update_grn(db: Session, grn_id: int, payload: GRNUpdateRequest) -> GRNResponse:
    grn = get_grn_or_404(db, grn_id)
    if (
        "vendor_challan_no" in payload.model_fields_set
        and payload.vendor_challan_no
        and payload.vendor_challan_no != grn.vendor_challan_no
    ):
        dup = db.execute(
            select(GoodsReceipt).where(
                GoodsReceipt.vendor_id == grn.vendor_id,
                GoodsReceipt.vendor_challan_no == payload.vendor_challan_no,
                GoodsReceipt.id != grn_id,
            )
        ).scalar_one_or_none()
        if dup is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Vendor challan '{payload.vendor_challan_no}' already exists for this vendor",
            )
        grn.vendor_challan_no = payload.vendor_challan_no

    if "received_date" in payload.model_fields_set and payload.received_date is not None:
        grn.received_date = payload.received_date
    if "notes" in payload.model_fields_set:
        grn.notes = payload.notes

    db.commit()
    return to_grn_response(get_grn_or_404(db, grn.id))


def delete_grn(db: Session, grn_id: int, current_user: User) -> None:
    """Safely reverse and delete a GRN only if received batch quantities remain unconsumed."""
    try:
        grn = (
            db.execute(
                select(GoodsReceipt)
                .options(
                    selectinload(GoodsReceipt.items).joinedload(GoodsReceiptItem.item),
                    selectinload(GoodsReceipt.items).joinedload(GoodsReceiptItem.po_item),
                )
                .where(GoodsReceipt.id == grn_id)
                .with_for_update()
            )
            .scalar_one_or_none()
        )
        if grn is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Goods Receipt not found")

        batch_ids = sorted({line.batch_id for line in grn.items})
        batches = (
            db.execute(
                select(StockBatch)
                .where(StockBatch.id.in_(batch_ids))
                .order_by(StockBatch.id.asc())
                .with_for_update()
            )
            .scalars()
            .all()
        )
        batch_map = {b.id: b for b in batches}

        for line in grn.items:
            batch = batch_map[line.batch_id]
            if batch.quantity < line.received_qty:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"Cannot reverse GRN {grn.grn_number}: batch {batch.batch_number} for "
                        f"{line.item.name} only has {batch.quantity} left (received {line.received_qty}); "
                        "some units have already been sold or adjusted"
                    ),
                )
            before_qty = batch.quantity
            batch.quantity = before_qty - line.received_qty
            record_stock_event(
                db,
                item_id=line.item_id,
                batch_id=batch.id,
                performed_by=current_user.id,
                event_type=StockEventType.ADJUSTMENT,
                quantity_delta=-line.received_qty,
                quantity_before=before_qty,
                quantity_after=batch.quantity,
                reference=grn.grn_number,
                notes=f"GRN reversed/deleted ({grn.vendor_challan_no})",
            )
            if line.po_item is not None:
                line.po_item.received_qty = max(0, line.po_item.received_qty - line.received_qty)

        if grn.purchase_order_id is not None:
            po = (
                db.execute(
                    select(PurchaseOrder)
                    .options(selectinload(PurchaseOrder.items))
                    .where(PurchaseOrder.id == grn.purchase_order_id)
                    .with_for_update()
                )
                .scalar_one_or_none()
            )
            if po is not None:
                _refresh_po_receipt_status(po)

        db.delete(grn)
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


def build_grn_template_xlsx(db: Session, po_id: int | None = None) -> BytesIO:
    """Build a blank GRN .xlsx template or pre-fill pending items from a PO."""
    if po_id is None:
        return build_xlsx_template("GoodsReceipt", GRN_HEADERS, GRN_SAMPLE)

    po = get_po_or_404(db, po_id)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "GoodsReceipt"
    sheet.append(GRN_HEADERS)

    pending_lines = [line for line in po.items if line.ordered_qty > line.received_qty]
    if not pending_lines:
        sheet.append(GRN_SAMPLE)
    else:
        for line in pending_lines:
            sheet.append(
                [
                    sanitize_excel_cell(po.vendor.code),
                    "",
                    sanitize_excel_cell(po.po_number),
                    "WAREHOUSE",
                    sanitize_excel_cell(line.item.sku),
                    "",
                    "2028-06-30",
                    line.ordered_qty - line.received_qty,
                    float(line.expected_unit_cost),
                    date.today().isoformat(),
                    "",
                ]
            )
    _style_header_and_widths(sheet, len(GRN_HEADERS))
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return output


def export_grn_xlsx(db: Session, grn_id: int) -> tuple[str, BytesIO]:
    """Export a GRN discrepancy & batch summary .xlsx workbook."""
    grn = get_grn_or_404(db, grn_id)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "GoodsReceipt"

    sheet.append(["GRN Number", sanitize_excel_cell(grn.grn_number), "Received Date", grn.received_date.isoformat()])
    sheet.append(
        [
            "Vendor",
            sanitize_excel_cell(f"{grn.vendor.name} ({grn.vendor.code})"),
            "Vendor Challan",
            sanitize_excel_cell(grn.vendor_challan_no),
        ]
    )
    if grn.purchase_order:
        sheet.append(["PO Number", sanitize_excel_cell(grn.purchase_order.po_number)])
    sheet.append([])

    headers = [
        "sku",
        "medicine",
        "batch_number",
        "expiry_date",
        "ordered_qty",
        "received_qty",
        "shortage_qty",
        "unit_cost",
    ]
    sheet.append(headers)
    for line in grn.items:
        shortage = max(0, line.ordered_qty - line.received_qty) if line.ordered_qty is not None else 0
        sheet.append(
            [
                sanitize_excel_cell(line.item.sku),
                sanitize_excel_cell(line.item.name),
                sanitize_excel_cell(line.batch_number),
                line.expiry_date.isoformat(),
                line.ordered_qty if line.ordered_qty is not None else "",
                line.received_qty,
                shortage,
                float(line.unit_cost),
            ]
        )
    _style_header_and_widths(sheet, len(headers))
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return f"{grn.grn_number}.xlsx", output


def build_grn_pdf(grn: GoodsReceipt) -> BytesIO:
    """Render an A4 Goods Receipt Note (GRN) PDF comparing PO Ordered vs Received."""
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=f"GRN {grn.grn_number}",
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "GRNTitle",
        parent=styles["Heading1"],
        fontSize=18,
        textColor=colors.HexColor("#065F46"),
        spaceAfter=4,
    )
    muted_style = ParagraphStyle(
        "GRNMuted",
        parent=styles["Normal"],
        fontSize=9,
        textColor=colors.HexColor("#4B5563"),
        leading=13,
    )
    normal_style = ParagraphStyle(
        "GRNBody",
        parent=styles["Normal"],
        fontSize=9,
        leading=12,
    )

    right_bold_style = ParagraphStyle(
        "GRNRightBold",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=10,
        alignment=2,
        textColor=colors.HexColor("#065F46"),
    )

    elements = [
        Paragraph("PharmaCore MS — Goods Receipt Note (GRN)", title_style),
        Paragraph(
            f"<b>GRN No:</b> {escape(grn.grn_number)} &nbsp;&nbsp;|&nbsp;&nbsp; "
            f"<b>Received Date:</b> {escape(grn.received_date.isoformat())} &nbsp;&nbsp;|&nbsp;&nbsp; "
            f"<b>Received By:</b> {escape(grn.receiver.name)}",
            muted_style,
        ),
        Spacer(1, 6 * mm),
    ]

    meta_table = Table(
        [
            [
                Paragraph(
                    f"<b>Vendor:</b> {escape(grn.vendor.name)} ({escape(grn.vendor.code)})",
                    normal_style,
                ),
                Paragraph(
                    f"<b>Vendor Challan / Bill #:</b> {escape(grn.vendor_challan_no)}",
                    normal_style,
                ),
            ],
            [
                Paragraph(
                    f"<b>Linked PO:</b> {escape(grn.purchase_order.po_number if grn.purchase_order else 'Direct Receipt')}",
                    normal_style,
                ),
                Paragraph(f"<b>Notes:</b> {escape(grn.notes or '—')}", normal_style),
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
        ["#", "Medicine (SKU)", "Batch", "Expiry", "Ord", "Rec", "Short", "Unit Price", "Total"],
    ]
    grand_total = Decimal("0.00")
    for idx, line in enumerate(grn.items, start=1):
        shortage = max(0, line.ordered_qty - line.received_qty) if line.ordered_qty is not None else 0
        grand_total += line.line_total
        table_rows.append(
            [
                str(idx),
                Paragraph(
                    f"{escape(line.item.name)}<br/><font size='7' color='#6B7280'>{escape(line.item.sku)} ({escape(line.item.unit)})</font>",
                    normal_style,
                ),
                escape(line.batch_number),
                line.expiry_date.isoformat(),
                str(line.ordered_qty) if line.ordered_qty is not None else "—",
                str(line.received_qty),
                str(shortage) if line.ordered_qty is not None else "—",
                f"Rs. {line.unit_cost:.2f}",
                f"Rs. {line.line_total:.2f}",
            ]
        )

    line_table = Table(
        table_rows,
        colWidths=[7 * mm, 46 * mm, 22 * mm, 20 * mm, 12 * mm, 12 * mm, 11 * mm, 23 * mm, 25 * mm],
        repeatRows=1,
    )
    line_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#065F46")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#D1D5DB")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ALIGN", (4, 1), (-1, -1), "RIGHT"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    elements.extend([line_table, Spacer(1, 5 * mm)])

    summary_table = Table(
        [
            [
                Paragraph("Total GRN Value:", right_bold_style),
                Paragraph(f"Rs. {round_money(grand_total):.2f}", right_bold_style),
            ]
        ],
        colWidths=[140 * mm, 38 * mm],
    )
    summary_table.setStyle(
        TableStyle(
            [
                ("LINEABOVE", (0, 0), (-1, 0), 0.8, colors.HexColor("#065F46")),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elements.append(summary_table)

    doc.build(elements)
    buffer.seek(0)
    return buffer


def process_grn_import(db: Session, upload: UploadFile, current_user: User) -> ExcelImportSummary:
    """Validate a GRN .xlsx upload grouped by (vendor_code, vendor_challan_no)."""
    filename, rows = _read_excel_rows(
        upload,
        required_headers=[
            "vendor_code",
            "vendor_challan_no",
            "sku",
            "batch_number",
            "expiry_date",
            "received_qty",
        ],
    )
    errors: list[ImportRowError] = []
    grouped: dict[tuple[str, str], list[tuple[int, GRNImportRow, Vendor, Item, PurchaseOrder | None]]] = defaultdict(list)

    for row_num, raw_row in rows:
        raw_sku = str(raw_row.get("sku")).strip() if raw_row.get("sku") is not None else None
        normalized = dict(raw_row)
        normalized["expiry_date"] = _normalize_excel_date(raw_row.get("expiry_date"))
        normalized["received_date"] = _normalize_excel_date(raw_row.get("received_date"))
        if normalized.get("unit_cost") is None:
            normalized["unit_cost"] = Decimal("0.00")
        try:
            parsed = GRNImportRow.model_validate(normalized)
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

        item = db.execute(select(Item).where(Item.sku == parsed.sku)).scalar_one_or_none()
        if item is None:
            errors.append(ImportRowError(row=row_num, sku=parsed.sku, error=f"SKU '{parsed.sku}' not found"))
            continue

        po: PurchaseOrder | None = None
        if parsed.po_number:
            po = db.execute(select(PurchaseOrder).where(PurchaseOrder.po_number == parsed.po_number)).scalar_one_or_none()
            if po is None:
                errors.append(
                    ImportRowError(
                        row=row_num,
                        sku=parsed.sku,
                        error=f"Purchase Order '{parsed.po_number}' not found",
                    )
                )
                continue

        grouped[(parsed.vendor_code, parsed.vendor_challan_no)].append(
            (row_num, parsed, vendor, item, po)
        )

    inserted = 0
    for (_, challan_no), entries in grouped.items():
        po_ids = {entry[4].id if entry[4] else None for entry in entries}
        if len(po_ids) > 1:
            for row_num, parsed, _, _, _ in entries:
                errors.append(
                    ImportRowError(
                        row=row_num,
                        sku=parsed.sku,
                        error=f"Challan '{challan_no}' cannot mix multiple Purchase Orders",
                    )
                )
            continue

        vendor = entries[0][2]
        po = entries[0][4]
        first_parsed = entries[0][1]
        lines = [
            GRNLineInput(
                item_id=item.id,
                batch_number=parsed.batch_number,
                expiry_date=parsed.expiry_date,
                received_qty=parsed.received_qty,
                unit_cost=parsed.unit_cost,
            )
            for _, parsed, _, item, _ in entries
        ]

        try:
            target_store = get_store_by_code(
                db, (first_parsed.store_code or WAREHOUSE_STORE_CODE).strip().upper()
            )
            create_grn_in_tx(
                db,
                GRNCreateRequest(
                    vendor_id=vendor.id,
                    store_id=target_store.id,
                    purchase_order_id=po.id if po else None,
                    vendor_challan_no=challan_no,
                    received_date=first_parsed.received_date,
                    notes=first_parsed.notes or f"Imported from {filename}",
                    items=lines,
                ),
                current_user,
            )
            db.commit()
            inserted += len(lines)
        except HTTPException as exc:
            db.rollback()
            for row_num, parsed, _, _, _ in entries:
                errors.append(ImportRowError(row=row_num, sku=parsed.sku, error=str(exc.detail)))
        except Exception as exc:
            db.rollback()
            for row_num, parsed, _, _, _ in entries:
                errors.append(ImportRowError(row=row_num, sku=parsed.sku, error=str(exc)))

    return _save_import_log(
        db=db,
        user=current_user,
        import_type=ImportType.GRN,
        filename=filename,
        total_rows=len(rows),
        inserted=inserted,
        updated=0,
        errors=errors,
    )
