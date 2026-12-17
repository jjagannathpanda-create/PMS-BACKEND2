from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
from io import BytesIO
from uuid import uuid4
from xml.sax.saxutils import escape

from fastapi import HTTPException, status
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.models.item import Item, StockBatch
from app.models.stock_event import StockEventType
from app.models.store import Store
from app.models.transfer import StockTransfer, StockTransferItem, TransferStatus
from app.models.user import User, UserRole
from app.schemas.transfer import (
    TransferCancelRequest,
    TransferCreateRequest,
    TransferDispatchLineInput,
    TransferDispatchRequest,
    TransferItemResponse,
    TransferReceiveRequest,
    TransferResponse,
)
from app.services.billing_utils import round_money
from app.services.stock_event_service import record_stock_event
from app.services.store_service import (
    PHARMACY_STORE_CODE,
    WAREHOUSE_STORE_CODE,
    get_store_by_code,
)


def _next_transfer_number() -> str:
    return f"TRF-{date.today().strftime('%Y%m%d')}-{uuid4().hex[:6].upper()}"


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


def get_transfer_or_404(db: Session, transfer_id: int) -> StockTransfer:
    stmt = (
        select(StockTransfer)
        .options(
            joinedload(StockTransfer.from_store),
            joinedload(StockTransfer.to_store),
            joinedload(StockTransfer.requester),
            joinedload(StockTransfer.dispatcher),
            joinedload(StockTransfer.receiver),
            selectinload(StockTransfer.items).joinedload(StockTransferItem.item),
        )
        .where(StockTransfer.id == transfer_id)
    )
    transfer = db.execute(stmt).scalar_one_or_none()
    if transfer is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Stock transfer not found"
        )
    return transfer


def to_transfer_response(transfer: StockTransfer) -> TransferResponse:
    item_rows: list[TransferItemResponse] = []
    total_req = 0
    total_disp = 0
    total_recv = 0

    for line in transfer.items:
        total_req += line.requested_qty
        total_disp += line.dispatched_qty
        total_recv += line.received_qty
        shortage = (
            max(0, line.dispatched_qty - line.received_qty)
            if transfer.status == TransferStatus.ARRIVED
            else 0
        )
        item_rows.append(
            TransferItemResponse(
                id=line.id,
                item_id=line.item_id,
                sku=line.item.sku,
                item_name=line.item.name,
                unit=line.item.unit,
                source_batch_id=line.source_batch_id,
                batch_number=line.batch_number,
                expiry_date=line.expiry_date,
                unit_cost=line.unit_cost,
                requested_qty=line.requested_qty,
                dispatched_qty=line.dispatched_qty,
                received_qty=line.received_qty,
                shortage_qty=shortage,
                notes=line.notes,
            )
        )

    return TransferResponse(
        id=transfer.id,
        transfer_number=transfer.transfer_number,
        from_store_id=transfer.from_store_id,
        from_store_code=transfer.from_store.code,
        from_store_name=transfer.from_store.name,
        to_store_id=transfer.to_store_id,
        to_store_code=transfer.to_store.code,
        to_store_name=transfer.to_store.name,
        status=transfer.status,
        requested_by=transfer.requested_by,
        requested_by_name=transfer.requester.name,
        dispatched_by=transfer.dispatched_by,
        dispatched_by_name=transfer.dispatcher.name if transfer.dispatcher else None,
        received_by=transfer.received_by,
        received_by_name=transfer.receiver.name if transfer.receiver else None,
        requested_at=transfer.requested_at,
        dispatched_at=transfer.dispatched_at,
        arrived_at=transfer.arrived_at,
        notes=transfer.notes,
        total_requested_qty=total_req,
        total_dispatched_qty=total_disp,
        total_received_qty=total_recv,
        created_at=transfer.created_at,
        updated_at=transfer.updated_at,
        items=item_rows,
    )


def list_transfers(
    db: Session,
    *,
    status_filter: TransferStatus | None = None,
    q: str | None = None,
) -> list[TransferResponse]:
    stmt = (
        select(StockTransfer)
        .options(
            joinedload(StockTransfer.from_store),
            joinedload(StockTransfer.to_store),
            joinedload(StockTransfer.requester),
            joinedload(StockTransfer.dispatcher),
            joinedload(StockTransfer.receiver),
            selectinload(StockTransfer.items).joinedload(StockTransferItem.item),
        )
        .order_by(StockTransfer.created_at.desc(), StockTransfer.id.desc())
    )
    if status_filter is not None:
        stmt = stmt.where(StockTransfer.status == status_filter)

    if q and q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                StockTransfer.transfer_number.ilike(pattern),
                StockTransfer.notes.ilike(pattern),
                StockTransfer.items.any(
                    StockTransferItem.item.has(
                        or_(Item.name.ilike(pattern), Item.sku.ilike(pattern))
                    )
                ),
            )
        )

    rows = db.execute(stmt).scalars().all()
    return [to_transfer_response(row) for row in rows]


def _allocate_and_deduct_warehouse_batches(
    db: Session,
    *,
    transfer: StockTransfer,
    from_store: Store,
    dispatch_lines: list[TransferDispatchLineInput],
    requested_by_item: dict[int, int],
    items_map: dict[int, Item],
    current_user: User,
) -> list[StockTransferItem]:
    """Lock Warehouse batches, deduct dispatched quantities via FEFO or manual picks, and record events."""
    today = date.today()
    sorted_item_ids = sorted({line.item_id for line in dispatch_lines})

    locked_batches = (
        db.execute(
            select(StockBatch)
            .where(
                StockBatch.store_id == from_store.id,
                StockBatch.item_id.in_(sorted_item_ids),
                StockBatch.expiry_date > today,
                StockBatch.quantity > 0,
            )
            .order_by(
                StockBatch.item_id.asc(),
                StockBatch.expiry_date.asc(),
                StockBatch.id.asc(),
            )
            .with_for_update()
        )
        .scalars()
        .all()
    )

    batches_by_item: dict[int, list[StockBatch]] = defaultdict(list)
    batch_by_id: dict[int, StockBatch] = {}
    for b in locked_batches:
        batches_by_item[b.item_id].append(b)
        batch_by_id[b.id] = b

    allocated_rows: list[StockTransferItem] = []

    for line in dispatch_lines:
        item = items_map[line.item_id]
        req_qty_for_item = requested_by_item.get(line.item_id, 0)
        first_row_for_item = True

        if line.quantity == 0:
            if req_qty_for_item > 0:
                allocated_rows.append(
                    StockTransferItem(
                        transfer_id=transfer.id,
                        item_id=item.id,
                        source_batch_id=None,
                        batch_number=None,
                        expiry_date=None,
                        unit_cost=Decimal("0.00"),
                        requested_qty=req_qty_for_item,
                        dispatched_qty=0,
                        received_qty=0,
                        notes=line.notes,
                    )
                )
            continue

        if line.batches:
            manual_total = sum(b.quantity for b in line.batches)
            if manual_total != line.quantity:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Manual batch quantities ({manual_total}) must equal dispatch qty ({line.quantity}) for '{item.name}'",
                )
            for pick in line.batches:
                batch = batch_by_id.get(pick.batch_id)
                if batch is None or batch.item_id != line.item_id:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Selected batch #{pick.batch_id} is not available in Indent for '{item.name}'",
                    )
                if batch.quantity < pick.quantity:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=(
                            f"Insufficient Indent stock in batch '{batch.batch_number}' for '{item.name}' "
                            f"(requested {pick.quantity}, available {batch.quantity})"
                        ),
                    )
                before_qty = batch.quantity
                batch.quantity = before_qty - pick.quantity
                record_stock_event(
                    db,
                    store_id=from_store.id,
                    item_id=item.id,
                    batch_id=batch.id,
                    performed_by=current_user.id,
                    event_type=StockEventType.TRANSFER_OUT,
                    quantity_delta=-pick.quantity,
                    quantity_before=before_qty,
                    quantity_after=batch.quantity,
                    reference=transfer.transfer_number,
                    notes=f"Dispatched to {transfer.to_store.name}",
                )
                allocated_rows.append(
                    StockTransferItem(
                        transfer_id=transfer.id,
                        item_id=item.id,
                        source_batch_id=batch.id,
                        batch_number=batch.batch_number,
                        expiry_date=batch.expiry_date,
                        unit_cost=round_money(batch.purchase_price),
                        requested_qty=req_qty_for_item if first_row_for_item else 0,
                        dispatched_qty=pick.quantity,
                        received_qty=0,
                        notes=line.notes,
                    )
                )
                first_row_for_item = False
        else:
            candidates = batches_by_item.get(line.item_id, [])
            available = sum(b.quantity for b in candidates)
            if available < line.quantity:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Insufficient non-expired Indent stock for '{item.name}' (SKU {item.sku}): "
                        f"requested {line.quantity}, available {available}"
                    ),
                )
            remaining = line.quantity
            for batch in candidates:
                if remaining <= 0:
                    break
                if batch.quantity <= 0:
                    continue
                take = min(batch.quantity, remaining)
                before_qty = batch.quantity
                batch.quantity = before_qty - take
                remaining -= take

                record_stock_event(
                    db,
                    store_id=from_store.id,
                    item_id=item.id,
                    batch_id=batch.id,
                    performed_by=current_user.id,
                    event_type=StockEventType.TRANSFER_OUT,
                    quantity_delta=-take,
                    quantity_before=before_qty,
                    quantity_after=batch.quantity,
                    reference=transfer.transfer_number,
                    notes=f"Dispatched to {transfer.to_store.name}",
                )
                allocated_rows.append(
                    StockTransferItem(
                        transfer_id=transfer.id,
                        item_id=item.id,
                        source_batch_id=batch.id,
                        batch_number=batch.batch_number,
                        expiry_date=batch.expiry_date,
                        unit_cost=round_money(batch.purchase_price),
                        requested_qty=req_qty_for_item if first_row_for_item else 0,
                        dispatched_qty=take,
                        received_qty=0,
                        notes=line.notes,
                    )
                )
                first_row_for_item = False

    return allocated_rows


def create_transfer(
    db: Session,
    payload: TransferCreateRequest,
    current_user: User,
) -> TransferResponse:
    """Create a Pharmacy request (Requested) or Admin direct send (In Transit)."""
    if payload.mode == "direct_send" and current_user.role != UserRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Admin users can send stock directly from Indent",
        )

    try:
        warehouse = get_store_by_code(db, WAREHOUSE_STORE_CODE)
        pharmacy = get_store_by_code(db, PHARMACY_STORE_CODE)

        grouped_qty: dict[int, int] = {}
        grouped_notes: dict[int, str | None] = {}
        for line in payload.items:
            grouped_qty[line.item_id] = grouped_qty.get(line.item_id, 0) + line.quantity
            if line.notes:
                grouped_notes[line.item_id] = line.notes

        items_map = _fetch_items_map(db, list(grouped_qty.keys()))
        now_utc = datetime.now(timezone.utc)

        transfer = StockTransfer(
            transfer_number=_next_transfer_number(),
            from_store_id=warehouse.id,
            to_store_id=pharmacy.id,
            status=(
                TransferStatus.IN_TRANSIT
                if payload.mode == "direct_send"
                else TransferStatus.REQUESTED
            ),
            requested_by=current_user.id,
            dispatched_by=current_user.id if payload.mode == "direct_send" else None,
            requested_at=now_utc,
            dispatched_at=now_utc if payload.mode == "direct_send" else None,
            notes=payload.notes,
        )
        transfer.from_store = warehouse
        transfer.to_store = pharmacy
        db.add(transfer)
        db.flush()

        if payload.mode == "request":
            for item_id, qty in grouped_qty.items():
                db.add(
                    StockTransferItem(
                        transfer_id=transfer.id,
                        item_id=item_id,
                        requested_qty=qty,
                        dispatched_qty=0,
                        received_qty=0,
                        notes=grouped_notes.get(item_id),
                    )
                )
        else:
            dispatch_lines = [
                TransferDispatchLineInput(
                    item_id=item_id,
                    quantity=qty,
                    notes=grouped_notes.get(item_id),
                )
                for item_id, qty in grouped_qty.items()
            ]
            allocated = _allocate_and_deduct_warehouse_batches(
                db,
                transfer=transfer,
                from_store=warehouse,
                dispatch_lines=dispatch_lines,
                requested_by_item=grouped_qty,
                items_map=items_map,
                current_user=current_user,
            )
            for row in allocated:
                db.add(row)

        db.commit()
        return to_transfer_response(get_transfer_or_404(db, transfer.id))
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


def dispatch_transfer(
    db: Session,
    transfer_id: int,
    payload: TransferDispatchRequest,
    current_user: User,
) -> TransferResponse:
    """Dispatch a Requested transfer from Warehouse into In Transit status (Admin only)."""
    try:
        transfer = (
            db.execute(
                select(StockTransfer)
                .options(
                    selectinload(StockTransfer.from_store),
                    selectinload(StockTransfer.to_store),
                    selectinload(StockTransfer.items),
                )
                .where(StockTransfer.id == transfer_id)
                .with_for_update(of=StockTransfer)
            )
            .scalar_one_or_none()
        )
        if transfer is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Stock transfer not found"
            )
        if transfer.status != TransferStatus.REQUESTED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Only Requested transfers can be dispatched (current: {transfer.status.value})",
            )

        requested_by_item: dict[int, int] = defaultdict(int)
        notes_by_item: dict[int, str | None] = {}
        for existing_line in transfer.items:
            requested_by_item[existing_line.item_id] += existing_line.requested_qty
            if existing_line.notes:
                notes_by_item[existing_line.item_id] = existing_line.notes

        if payload.items:
            consolidated: dict[int, TransferDispatchLineInput] = {}
            for line in payload.items:
                if line.item_id in consolidated:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Duplicate item_id {line.item_id} in dispatch payload",
                    )
                consolidated[line.item_id] = line
            dispatch_lines = list(consolidated.values())
        else:
            dispatch_lines = [
                TransferDispatchLineInput(
                    item_id=item_id,
                    quantity=req_qty,
                    notes=notes_by_item.get(item_id),
                )
                for item_id, req_qty in requested_by_item.items()
            ]

        if sum(line.quantity for line in dispatch_lines) <= 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Dispatch quantity must be greater than 0 for at least one medicine",
            )

        items_map = _fetch_items_map(db, [line.item_id for line in dispatch_lines])
        allocated_rows = _allocate_and_deduct_warehouse_batches(
            db,
            transfer=transfer,
            from_store=transfer.from_store,
            dispatch_lines=dispatch_lines,
            requested_by_item=requested_by_item,
            items_map=items_map,
            current_user=current_user,
        )

        # Replace unbatched request placeholder lines with batch-exact dispatched lines.
        transfer.items.clear()
        db.flush()
        for row in allocated_rows:
            transfer.items.append(row)

        transfer.status = TransferStatus.IN_TRANSIT
        transfer.dispatched_by = current_user.id
        transfer.dispatched_at = datetime.now(timezone.utc)
        if payload.notes is not None:
            transfer.notes = payload.notes

        db.commit()
        return to_transfer_response(get_transfer_or_404(db, transfer.id))
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


def receive_transfer(
    db: Session,
    transfer_id: int,
    payload: TransferReceiveRequest,
    current_user: User,
) -> TransferResponse:
    """Confirm arrival of an In Transit shipment and add stock to Pharmacy Store (Pharmacist only)."""
    if current_user.role != UserRole.PHARMACIST:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Pharmacist users can confirm arrival of an In Transit shipment",
        )
    try:
        transfer = (
            db.execute(
                select(StockTransfer)
                .options(
                    selectinload(StockTransfer.from_store),
                    selectinload(StockTransfer.to_store),
                    selectinload(StockTransfer.items).joinedload(StockTransferItem.item),
                )
                .where(StockTransfer.id == transfer_id)
                .with_for_update(of=StockTransfer)
            )
            .scalar_one_or_none()
        )
        if transfer is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Stock transfer not found"
            )
        if transfer.status != TransferStatus.IN_TRANSIT:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Only In Transit transfers can be marked Arrived (current: {transfer.status.value})",
            )

        overrides: dict[int, tuple[int, str | None]] = {}
        if payload.items:
            for item_in in payload.items:
                overrides[item_in.transfer_item_id] = (
                    item_in.received_qty,
                    item_in.notes,
                )

        for line in transfer.items:
            if line.id in overrides:
                recv_qty, line_note = overrides[line.id]
                if recv_qty > line.dispatched_qty:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=(
                            f"Received qty ({recv_qty}) cannot exceed dispatched qty ({line.dispatched_qty}) "
                            f"for '{line.item.name}'"
                        ),
                    )
                if line_note is not None:
                    line.notes = line_note
            else:
                recv_qty = line.dispatched_qty

            line.received_qty = recv_qty
            if recv_qty <= 0:
                continue

            if not line.batch_number or not line.expiry_date:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Transfer line #{line.id} is missing batch details",
                )

            dest_batch = (
                db.execute(
                    select(StockBatch)
                    .where(
                        StockBatch.store_id == transfer.to_store_id,
                        StockBatch.item_id == line.item_id,
                        StockBatch.batch_number == line.batch_number,
                    )
                    .with_for_update()
                )
                .scalar_one_or_none()
            )
            if dest_batch is None:
                before_qty = 0
                dest_batch = StockBatch(
                    store_id=transfer.to_store_id,
                    item_id=line.item_id,
                    batch_number=line.batch_number,
                    expiry_date=line.expiry_date,
                    quantity=recv_qty,
                    purchase_price=round_money(line.unit_cost),
                )
                db.add(dest_batch)
                db.flush()
            else:
                before_qty = dest_batch.quantity
                dest_batch.quantity = before_qty + recv_qty
                dest_batch.expiry_date = line.expiry_date
                if line.unit_cost > 0:
                    dest_batch.purchase_price = round_money(line.unit_cost)

            record_stock_event(
                db,
                store_id=transfer.to_store_id,
                item_id=line.item_id,
                batch_id=dest_batch.id,
                performed_by=current_user.id,
                event_type=StockEventType.TRANSFER_IN,
                quantity_delta=recv_qty,
                quantity_before=before_qty,
                quantity_after=dest_batch.quantity,
                reference=transfer.transfer_number,
                notes=f"Arrived from {transfer.from_store.name}",
            )

        transfer.status = TransferStatus.ARRIVED
        transfer.received_by = current_user.id
        transfer.arrived_at = datetime.now(timezone.utc)
        if payload.notes is not None:
            transfer.notes = payload.notes

        db.commit()
        return to_transfer_response(get_transfer_or_404(db, transfer.id))
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


def cancel_transfer(
    db: Session,
    transfer_id: int,
    payload: TransferCancelRequest,
    current_user: User,
) -> TransferResponse:
    """Cancel a Requested transfer or recall an In Transit shipment back to Warehouse."""
    try:
        transfer = (
            db.execute(
                select(StockTransfer)
                .options(
                    selectinload(StockTransfer.from_store),
                    selectinload(StockTransfer.to_store),
                    selectinload(StockTransfer.items),
                )
                .where(StockTransfer.id == transfer_id)
                .with_for_update(of=StockTransfer)
            )
            .scalar_one_or_none()
        )
        if transfer is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Stock transfer not found"
            )
        if transfer.status == TransferStatus.ARRIVED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Arrived transfers cannot be cancelled",
            )
        if transfer.status == TransferStatus.CANCELLED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Transfer is already cancelled",
            )

        if transfer.status == TransferStatus.IN_TRANSIT:
            if current_user.role != UserRole.ADMIN:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Only Admin users can cancel or recall an In Transit shipment",
                )
            for line in transfer.items:
                if line.dispatched_qty <= 0 or line.source_batch_id is None:
                    continue
                src_batch = (
                    db.execute(
                        select(StockBatch)
                        .where(StockBatch.id == line.source_batch_id)
                        .with_for_update()
                    )
                    .scalar_one_or_none()
                )
                if src_batch is not None:
                    before_qty = src_batch.quantity
                    src_batch.quantity = before_qty + line.dispatched_qty
                    record_stock_event(
                        db,
                        store_id=transfer.from_store_id,
                        item_id=line.item_id,
                        batch_id=src_batch.id,
                        performed_by=current_user.id,
                        event_type=StockEventType.TRANSFER_IN,
                        quantity_delta=line.dispatched_qty,
                        quantity_before=before_qty,
                        quantity_after=src_batch.quantity,
                        reference=f"CANCEL-{transfer.transfer_number}",
                        notes=payload.notes or "In-transit shipment recalled to Indent",
                    )

        transfer.status = TransferStatus.CANCELLED
        if payload.notes is not None:
            transfer.notes = payload.notes

        db.commit()
        return to_transfer_response(get_transfer_or_404(db, transfer.id))
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


def build_transfer_pdf(transfer: StockTransfer) -> BytesIO:
    """Render an A4 Store Transfer Slip PDF using ReportLab."""
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=f"Transfer {transfer.transfer_number}",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "TransferTitle",
        parent=styles["Heading1"],
        fontSize=17,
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
        "TransferBody",
        parent=styles["Normal"],
        fontSize=8,
        leading=10,
    )
    right_bold_style = ParagraphStyle(
        "TransferRightBold",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=10,
        alignment=2,
        textColor=colors.HexColor("#065F46"),
    )

    status_label = transfer.status.value.replace("_", " ").title()
    elements = [
        Paragraph("PharmaCore MS — Stock Transfer Slip", title_style),
        Paragraph(
            f"<b>Transfer #:</b> {escape(transfer.transfer_number)} &nbsp;&nbsp;|&nbsp;&nbsp; "
            f"<b>Status:</b> {escape(status_label)}<br/>"
            f"<b>Route:</b> {escape(transfer.from_store.name)} &rarr; {escape(transfer.to_store.name)}<br/>"
            f"<b>Requested:</b> {transfer.requested_at.strftime('%d %b %Y %H:%M')} by {escape(transfer.requester.name)}<br/>"
            + (
                f"<b>Dispatched (In Transit):</b> {transfer.dispatched_at.strftime('%d %b %Y %H:%M')} by {escape(transfer.dispatcher.name)}<br/>"
                if transfer.dispatched_at and transfer.dispatcher
                else ""
            )
            + (
                f"<b>Arrived:</b> {transfer.arrived_at.strftime('%d %b %Y %H:%M')} by {escape(transfer.receiver.name)}<br/>"
                if transfer.arrived_at and transfer.receiver
                else ""
            )
            + (f"<b>Notes:</b> {escape(transfer.notes)}" if transfer.notes else ""),
            muted_style,
        ),
        Spacer(1, 10),
    ]

    table_data: list[list[object]] = [
        ["#", "Medicine (SKU)", "UOM", "Batch", "Expiry", "Req", "Sent", "Arr", "Short", "Unit Price", "Total"]
    ]
    grand_total = Decimal("0.00")
    for idx, line in enumerate(transfer.items, start=1):
        shortage = (
            max(0, line.dispatched_qty - line.received_qty)
            if transfer.status == TransferStatus.ARRIVED
            else 0
        )
        batch_label = (
            line.batch_number
            if line.batch_number
            else ("Not Sent" if transfer.status != TransferStatus.REQUESTED else "Pending")
        )
        valued_qty = (
            line.received_qty
            if transfer.status == TransferStatus.ARRIVED
            else line.dispatched_qty
        )
        has_price = transfer.status != TransferStatus.REQUESTED and line.dispatched_qty > 0
        line_total = (
            round_money(Decimal(valued_qty) * line.unit_cost)
            if has_price
            else Decimal("0.00")
        )
        grand_total += line_total

        table_data.append(
            [
                str(idx),
                Paragraph(
                    f"{escape(line.item.name)}<br/><font size='6.5' color='#6B7280'>{escape(line.item.sku)}</font>",
                    normal_style,
                ),
                escape(line.item.unit),
                escape(batch_label),
                line.expiry_date.strftime("%d %b %Y") if line.expiry_date else "—",
                str(line.requested_qty),
                str(line.dispatched_qty),
                str(line.received_qty),
                str(shortage) if transfer.status == TransferStatus.ARRIVED else "—",
                f"Rs. {line.unit_cost:.2f}" if has_price else "—",
                f"Rs. {line_total:.2f}" if has_price else "—",
            ]
        )

    table = Table(
        table_data,
        colWidths=[7 * mm, 38 * mm, 13 * mm, 19 * mm, 19 * mm, 10 * mm, 10 * mm, 10 * mm, 10 * mm, 20 * mm, 22 * mm],
        repeatRows=1,
    )
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#065F46")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#D1D5DB")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F9FAFB")]),
                ("ALIGN", (5, 1), (-1, -1), "RIGHT"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 3),
                ("RIGHTPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    elements.extend([table, Spacer(1, 5 * mm)])

    summary_table = Table(
        [
            [
                Paragraph("Total Indent Value:", right_bold_style),
                Paragraph(
                    f"Rs. {round_money(grand_total):.2f}"
                    if transfer.status != TransferStatus.REQUESTED
                    else "Pending Dispatch",
                    right_bold_style,
                ),
            ]
        ],
        colWidths=[136 * mm, 42 * mm],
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
