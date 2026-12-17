from datetime import date
from io import BytesIO

from fastapi import HTTPException, status
from openpyxl import Workbook
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.models.item import Item, StockBatch
from app.models.stock_event import StockEvent, StockEventType
from app.models.store import Store
from app.models.user import User
from app.schemas.item import StockBatchResponse
from app.schemas.stock import StockAdjustmentRequest, StockEventResponse
from app.services.billing_utils import local_date_range


def record_stock_event(
    db: Session,
    *,
    item_id: int,
    batch_id: int,
    performed_by: int,
    event_type: StockEventType,
    quantity_delta: int,
    quantity_before: int,
    quantity_after: int,
    store_id: int | None = None,
    reference: str | None = None,
    notes: str | None = None,
) -> StockEvent:
    """Append an immutable StockEvent row inside the caller's active transaction."""
    resolved_store_id = store_id
    if resolved_store_id is None:
        batch = db.get(StockBatch, batch_id)
        if batch is not None:
            resolved_store_id = batch.store_id

    event = StockEvent(
        store_id=resolved_store_id,
        item_id=item_id,
        batch_id=batch_id,
        performed_by=performed_by,
        event_type=event_type,
        quantity_delta=quantity_delta,
        quantity_before=quantity_before,
        quantity_after=quantity_after,
        reference=reference,
        notes=notes,
    )
    db.add(event)
    return event


def _to_event_response(event: StockEvent) -> StockEventResponse:
    return StockEventResponse(
        id=event.id,
        store_id=event.store_id,
        store_code=event.store.code if event.store else None,
        store_name=event.store.name if event.store else None,
        item_id=event.item_id,
        sku=event.item.sku,
        item_name=event.item.name,
        unit=event.item.unit,
        batch_id=event.batch_id,
        batch_number=event.batch.batch_number,
        performed_by=event.performed_by,
        performed_by_name=event.actor.name,
        event_type=event.event_type,
        quantity_delta=event.quantity_delta,
        quantity_before=event.quantity_before,
        quantity_after=event.quantity_after,
        reference=event.reference,
        notes=event.notes,
        created_at=event.created_at,
    )


def adjust_stock_batch(
    db: Session,
    payload: StockAdjustmentRequest,
    current_user: User,
) -> StockBatchResponse:
    """Atomically adjust a batch quantity or write off expired stock with an audit event."""
    try:
        batch = (
            db.execute(
                select(StockBatch)
                .options(selectinload(StockBatch.store))
                .where(StockBatch.id == payload.batch_id)
                .with_for_update(of=StockBatch)
            )
            .scalar_one_or_none()
        )
        if batch is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Stock batch not found",
            )

        today = date.today()
        before_qty = batch.quantity

        if payload.mode == "expired_disposal":
            if batch.expiry_date > today:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Only expired batches (expiry date <= today) can be disposed",
                )
            if before_qty <= 0:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Batch already has zero remaining quantity",
                )
            dispose_qty = (
                before_qty
                if payload.quantity_delta is None
                else abs(payload.quantity_delta)
            )
            if dispose_qty <= 0 or dispose_qty > before_qty:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Disposal quantity must be between 1 and {before_qty}",
                )
            delta = -dispose_qty
            event_type = StockEventType.EXPIRED_DISPOSAL
            reference = f"DISPOSE-{batch.batch_number}"
        else:
            if payload.quantity_delta is None or payload.quantity_delta == 0:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="quantity_delta must be a non-zero integer for manual adjustment",
                )
            if before_qty + payload.quantity_delta < 0:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Adjustment cannot make batch negative "
                        f"(current={before_qty}, delta={payload.quantity_delta})"
                    ),
                )
            delta = payload.quantity_delta
            event_type = StockEventType.ADJUSTMENT
            reference = f"ADJ-{batch.batch_number}"

        after_qty = before_qty + delta
        batch.quantity = after_qty

        record_stock_event(
            db,
            store_id=batch.store_id,
            item_id=batch.item_id,
            batch_id=batch.id,
            performed_by=current_user.id,
            event_type=event_type,
            quantity_delta=delta,
            quantity_before=before_qty,
            quantity_after=after_qty,
            reference=reference,
            notes=payload.notes,
        )
        db.commit()
        db.refresh(batch)
        return StockBatchResponse(
            id=batch.id,
            store_id=batch.store_id,
            store_code=batch.store.code if batch.store else None,
            store_name=batch.store.name if batch.store else None,
            item_id=batch.item_id,
            batch_number=batch.batch_number,
            expiry_date=batch.expiry_date,
            quantity=batch.quantity,
            purchase_price=batch.purchase_price,
            updated_at=batch.updated_at,
        )
    except Exception:
        db.rollback()
        raise


def list_stock_events(
    db: Session,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    event_type: StockEventType | None = None,
    store_code: str | None = None,
    q: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[StockEventResponse]:
    """Query stock movement ledger entries newest-first with optional filters."""
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="start_date cannot be after end_date",
        )

    stmt = (
        select(StockEvent)
        .join(Item, StockEvent.item_id == Item.id)
        .join(StockBatch, StockEvent.batch_id == StockBatch.id)
        .outerjoin(Store, StockEvent.store_id == Store.id)
        .options(
            joinedload(StockEvent.store),
            joinedload(StockEvent.item),
            joinedload(StockEvent.batch),
            joinedload(StockEvent.actor),
        )
        .order_by(StockEvent.created_at.desc(), StockEvent.id.desc())
    )

    if event_type is not None:
        stmt = stmt.where(StockEvent.event_type == event_type)

    if store_code and store_code.strip():
        stmt = stmt.where(Store.code == store_code.strip().upper())

    if q and q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Item.sku.ilike(pattern),
                Item.name.ilike(pattern),
                StockBatch.batch_number.ilike(pattern),
                StockEvent.reference.ilike(pattern),
                StockEvent.notes.ilike(pattern),
            )
        )

    if start_date or end_date:
        eff_start = start_date or date(1970, 1, 1)
        eff_end = end_date or date(2999, 12, 31)
        start_dt, end_exclusive_dt = local_date_range(eff_start, eff_end)
        if start_date:
            stmt = stmt.where(StockEvent.created_at >= start_dt)
        if end_date:
            stmt = stmt.where(StockEvent.created_at < end_exclusive_dt)

    rows = db.execute(stmt.offset(offset).limit(limit)).scalars().all()
    return [_to_event_response(row) for row in rows]


def build_stock_events_excel(
    db: Session,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    event_type: StockEventType | None = None,
    store_code: str | None = None,
    q: str | None = None,
) -> BytesIO:
    """Export filtered stock events as a formula-sanitized .xlsx workbook."""
    from app.services.excel_service import _style_header_and_widths, sanitize_excel_cell

    events = list_stock_events(
        db,
        start_date=start_date,
        end_date=end_date,
        event_type=event_type,
        store_code=store_code,
        q=q,
        limit=5000,
        offset=0,
    )

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "StockEvents"
    headers = [
        "Timestamp",
        "Store",
        "SKU",
        "Medicine",
        "Batch Number",
        "Event Type",
        "Delta",
        "Before Qty",
        "After Qty",
        "Reference",
        "Notes",
        "Performed By",
    ]
    sheet.append(headers)

    for ev in events:
        sheet.append(
            [
                ev.created_at.strftime("%Y-%m-%d %H:%M:%S"),
                sanitize_excel_cell(ev.store_name or "Pharmacy Store"),
                sanitize_excel_cell(ev.sku),
                sanitize_excel_cell(ev.item_name),
                sanitize_excel_cell(ev.batch_number),
                sanitize_excel_cell(ev.event_type.value.upper()),
                ev.quantity_delta,
                ev.quantity_before,
                ev.quantity_after,
                sanitize_excel_cell(ev.reference or ""),
                sanitize_excel_cell(ev.notes or ""),
                sanitize_excel_cell(ev.performed_by_name),
            ]
        )

    _style_header_and_widths(sheet, len(headers))
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return output
