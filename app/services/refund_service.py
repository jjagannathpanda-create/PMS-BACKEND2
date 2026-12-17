from collections import defaultdict
from datetime import date
from decimal import Decimal
from uuid import uuid4

from fastapi import HTTPException, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.models.invoice import Invoice, InvoiceItem
from app.models.item import StockBatch
from app.models.refund import SalesRefund, SalesRefundItem
from app.models.stock_event import StockEventType
from app.models.user import User
from app.schemas.invoice import (
    SalesRefundCreateRequest,
    SalesRefundItemResponse,
    SalesRefundResponse,
)
from app.services.billing_utils import local_date_range, round_money
from app.services.stock_event_service import record_stock_event


def to_refund_response(refund: SalesRefund) -> SalesRefundResponse:
    """Map a SalesRefund ORM model (with relations loaded) to its response schema."""
    return SalesRefundResponse(
        id=refund.id,
        refund_number=refund.refund_number,
        invoice_id=refund.invoice_id,
        invoice_number=refund.invoice.invoice_number,
        customer_name=refund.invoice.customer_name,
        processed_by=refund.processed_by,
        processed_by_name=refund.processor.name,
        payment_method=refund.payment_method,
        refund_subtotal=refund.refund_subtotal,
        refund_tax_total=refund.refund_tax_total,
        refund_total=refund.refund_total,
        reason=refund.reason,
        created_at=refund.created_at,
        items=[
            SalesRefundItemResponse(
                id=line.id,
                invoice_item_id=line.invoice_item_id,
                item_id=line.item_id,
                sku=line.item.sku,
                item_name=line.item.name,
                unit=line.item.unit,
                batch_id=line.batch_id,
                batch_number=line.batch.batch_number,
                expiry_date=line.batch.expiry_date,
                quantity=line.quantity,
                restocked=line.restocked,
                unit_price=line.unit_price,
                tax_amount=line.tax_amount,
                line_total=line.line_total,
            )
            for line in refund.items
        ],
    )


def _load_refund_or_404(db: Session, refund_id: int) -> SalesRefund:
    stmt = (
        select(SalesRefund)
        .options(
            joinedload(SalesRefund.invoice),
            joinedload(SalesRefund.processor),
            selectinload(SalesRefund.items).joinedload(SalesRefundItem.item),
            selectinload(SalesRefund.items).joinedload(SalesRefundItem.batch),
        )
        .where(SalesRefund.id == refund_id)
    )
    refund = db.execute(stmt).scalar_one_or_none()
    if refund is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Refund not found"
        )
    return refund


def create_sales_refund(
    db: Session,
    invoice_id: int,
    payload: SalesRefundCreateRequest,
    current_user: User,
) -> SalesRefundResponse:
    """Process a full or partial sales refund with batch-exact restocking inside a transaction."""
    today = date.today()

    try:
        # Lock the invoice row first so concurrent refund attempts serialize cleanly.
        invoice = (
            db.execute(
                select(Invoice).where(Invoice.id == invoice_id).with_for_update()
            )
            .scalar_one_or_none()
        )
        if invoice is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found"
            )

        invoice_lines = (
            db.execute(
                select(InvoiceItem)
                .options(
                    joinedload(InvoiceItem.item),
                    joinedload(InvoiceItem.batch),
                    selectinload(InvoiceItem.refund_items),
                )
                .where(InvoiceItem.invoice_id == invoice_id)
            )
            .scalars()
            .all()
        )
        line_map = {line.id: line for line in invoice_lines}

        # Combine duplicate (invoice_item_id, restock) entries while validating totals per line.
        grouped_requests: dict[tuple[int, bool], int] = defaultdict(int)
        requested_by_line: dict[int, int] = defaultdict(int)
        for req_line in payload.items:
            if req_line.invoice_item_id not in line_map:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Invoice line {req_line.invoice_item_id} does not belong to invoice {invoice.invoice_number}",
                )
            grouped_requests[(req_line.invoice_item_id, req_line.restock)] += req_line.quantity
            requested_by_line[req_line.invoice_item_id] += req_line.quantity

        prior_qty_by_line: dict[int, int] = {}
        prior_tax_by_line: dict[int, Decimal] = {}
        for inv_line in invoice_lines:
            prior_qty_by_line[inv_line.id] = sum(r.quantity for r in inv_line.refund_items)
            prior_tax_by_line[inv_line.id] = sum(
                (r.tax_amount for r in inv_line.refund_items), Decimal("0.00")
            )

        for inv_line_id, req_qty in requested_by_line.items():
            inv_line = line_map[inv_line_id]
            remaining = inv_line.quantity - prior_qty_by_line[inv_line_id]
            if req_qty > remaining:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Cannot refund {req_qty} of '{inv_line.item.name}' "
                        f"(batch {inv_line.batch.batch_number}); only {remaining} remaining"
                    ),
                )

        # Lock any stock batches that will receive restocked units.
        restock_batch_ids = sorted(
            {
                line_map[inv_line_id].batch_id
                for (inv_line_id, restock) in grouped_requests
                if restock
            }
        )
        locked_batches: dict[int, StockBatch] = {}
        if restock_batch_ids:
            batches = (
                db.execute(
                    select(StockBatch)
                    .where(StockBatch.id.in_(restock_batch_ids))
                    .order_by(StockBatch.id.asc())
                    .with_for_update()
                )
                .scalars()
                .all()
            )
            locked_batches = {b.id: b for b in batches}
            for batch in batches:
                if batch.expiry_date <= today:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=(
                            f"Cannot restock expired batch '{batch.batch_number}' "
                            f"(expired {batch.expiry_date.isoformat()}). Uncheck restock to refund without returning to shelf."
                        ),
                    )

        prior_refunds = (
            db.execute(select(SalesRefund).where(SalesRefund.invoice_id == invoice_id))
            .scalars()
            .all()
        )
        prior_refunded_money = sum(
            (r.refund_total for r in prior_refunds), Decimal("0.00")
        )
        max_refundable_money = max(
            Decimal("0.00"), round_money(invoice.grand_total - prior_refunded_money)
        )

        # Track remaining tax per invoice line across split restock/non-restock rows.
        running_qty_used = dict(prior_qty_by_line)
        running_tax_used = dict(prior_tax_by_line)

        refund_lines: list[SalesRefundItem] = []
        refund_subtotal = Decimal("0.00")
        refund_tax_total = Decimal("0.00")

        for (inv_line_id, restock), qty in grouped_requests.items():
            inv_line = line_map[inv_line_id]
            line_sub = round_money(inv_line.unit_price * qty)
            new_used_qty = running_qty_used[inv_line_id] + qty
            if new_used_qty == inv_line.quantity:
                line_tax = round_money(inv_line.tax_amount - running_tax_used[inv_line_id])
            else:
                line_tax = round_money(
                    inv_line.tax_amount * Decimal(qty) / Decimal(inv_line.quantity)
                )
            running_qty_used[inv_line_id] = new_used_qty
            running_tax_used[inv_line_id] = round_money(
                running_tax_used[inv_line_id] + line_tax
            )

            line_total = round_money(line_sub + line_tax)
            refund_subtotal += line_sub
            refund_tax_total += line_tax

            refund_lines.append(
                SalesRefundItem(
                    invoice_item_id=inv_line.id,
                    item_id=inv_line.item_id,
                    batch_id=inv_line.batch_id,
                    quantity=qty,
                    restocked=restock,
                    unit_price=inv_line.unit_price,
                    tax_amount=line_tax,
                    line_total=line_total,
                )
            )

        refund_subtotal = round_money(refund_subtotal)
        refund_tax_total = round_money(refund_tax_total)
        raw_gross = round_money(refund_subtotal + refund_tax_total)

        all_items_returned = all(
            running_qty_used[line.id] == line.quantity for line in invoice_lines
        )
        if all_items_returned:
            refund_total = max_refundable_money
        else:
            invoice_gross = round_money(invoice.subtotal + invoice.tax_total)
            if invoice.discount > 0 and invoice_gross > 0:
                discount_share = round_money(
                    raw_gross * invoice.discount / invoice_gross
                )
                refund_total = round_money(raw_gross - discount_share)
            else:
                refund_total = raw_gross
            refund_total = min(max_refundable_money, max(Decimal("0.00"), refund_total))

        refund = SalesRefund(
            refund_number=f"TMP-{uuid4().hex[:24]}",
            invoice_id=invoice.id,
            processed_by=current_user.id,
            payment_method=payload.payment_method,
            refund_subtotal=refund_subtotal,
            refund_tax_total=refund_tax_total,
            refund_total=refund_total,
            reason=payload.reason,
        )
        db.add(refund)
        db.flush()

        refund.refund_number = f"RFN-{today.strftime('%Y%m%d')}-{refund.id:05d}"

        for refund_line in refund_lines:
            refund_line.refund_id = refund.id
            db.add(refund_line)
            if refund_line.restocked:
                batch = locked_batches[refund_line.batch_id]
                before_qty = batch.quantity
                after_qty = before_qty + refund_line.quantity
                batch.quantity = after_qty
                record_stock_event(
                    db,
                    item_id=refund_line.item_id,
                    batch_id=batch.id,
                    performed_by=current_user.id,
                    event_type=StockEventType.REFUND_RESTOCK,
                    quantity_delta=refund_line.quantity,
                    quantity_before=before_qty,
                    quantity_after=after_qty,
                    reference=refund.refund_number,
                    notes=f"Return on {invoice.invoice_number}: {payload.reason}",
                )

        db.commit()
    except Exception:
        db.rollback()
        raise

    return to_refund_response(_load_refund_or_404(db, refund.id))


def get_invoice_refund_or_404(
    db: Session, invoice_id: int, refund_id: int
) -> SalesRefund:
    """Fetch a refund belonging to invoice_id with relations loaded or raise 404."""
    stmt = (
        select(SalesRefund)
        .options(
            joinedload(SalesRefund.invoice),
            joinedload(SalesRefund.processor),
            selectinload(SalesRefund.items).joinedload(SalesRefundItem.item),
            selectinload(SalesRefund.items).joinedload(SalesRefundItem.batch),
        )
        .where(SalesRefund.id == refund_id, SalesRefund.invoice_id == invoice_id)
    )
    refund = db.execute(stmt).scalar_one_or_none()
    if refund is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Refund not found"
        )
    return refund


def list_invoice_refunds(db: Session, invoice_id: int) -> list[SalesRefundResponse]:
    """List all refunds linked to a specific invoice."""
    exists = db.get(Invoice, invoice_id)
    if exists is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found"
        )

    stmt = (
        select(SalesRefund)
        .options(
            joinedload(SalesRefund.invoice),
            joinedload(SalesRefund.processor),
            selectinload(SalesRefund.items).joinedload(SalesRefundItem.item),
            selectinload(SalesRefund.items).joinedload(SalesRefundItem.batch),
        )
        .where(SalesRefund.invoice_id == invoice_id)
        .order_by(SalesRefund.created_at.desc(), SalesRefund.id.desc())
    )
    refunds = db.execute(stmt).scalars().all()
    return [to_refund_response(r) for r in refunds]


def list_recent_refunds(
    db: Session,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    q: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[SalesRefundResponse]:
    """List recent sales refunds with optional date range and search filters."""
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="start_date cannot be after end_date",
        )

    stmt = (
        select(SalesRefund)
        .join(Invoice, SalesRefund.invoice_id == Invoice.id)
        .options(
            joinedload(SalesRefund.invoice),
            joinedload(SalesRefund.processor),
            selectinload(SalesRefund.items).joinedload(SalesRefundItem.item),
            selectinload(SalesRefund.items).joinedload(SalesRefundItem.batch),
        )
        .order_by(SalesRefund.created_at.desc(), SalesRefund.id.desc())
    )

    if q and q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                SalesRefund.refund_number.ilike(pattern),
                Invoice.invoice_number.ilike(pattern),
                Invoice.customer_name.ilike(pattern),
                SalesRefund.reason.ilike(pattern),
            )
        )

    if start_date or end_date:
        eff_start = start_date or date(1970, 1, 1)
        eff_end = end_date or date(2999, 12, 31)
        start_dt, end_exclusive_dt = local_date_range(eff_start, eff_end)
        if start_date:
            stmt = stmt.where(SalesRefund.created_at >= start_dt)
        if end_date:
            stmt = stmt.where(SalesRefund.created_at < end_exclusive_dt)

    refunds = db.execute(stmt.offset(offset).limit(limit)).scalars().all()
    return [to_refund_response(r) for r in refunds]
