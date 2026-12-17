from collections import defaultdict
from datetime import date
from decimal import Decimal
from uuid import uuid4

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.models.invoice import Invoice, InvoiceItem
from app.models.item import Item, StockBatch
from app.models.refund import SalesRefund, SalesRefundItem
from app.models.stock_event import StockEventType
from app.models.store import Store
from app.models.user import User
from app.schemas.invoice import (
    InvoiceCreateRequest,
    InvoiceDetailResponse,
    InvoiceItemResponse,
    InvoiceSummaryResponse,
)
from app.services.billing_utils import local_date_range, round_money as _money
from app.services.refund_service import to_refund_response
from app.services.stock_event_service import record_stock_event


def _refunded_total_for_invoice(invoice: Invoice) -> Decimal:
    return _money(sum((r.refund_total for r in invoice.refunds), Decimal("0.00")))


def to_invoice_summary(invoice: Invoice) -> InvoiceSummaryResponse:
    """Map an Invoice ORM model (with pharmacist & refunds loaded) to a summary schema."""
    refunded_total = _refunded_total_for_invoice(invoice)
    net_total = max(Decimal("0.00"), _money(invoice.grand_total - refunded_total))
    return InvoiceSummaryResponse(
        id=invoice.id,
        invoice_number=invoice.invoice_number,
        customer_name=invoice.customer_name,
        customer_phone=invoice.customer_phone,
        pharmacist_id=invoice.pharmacist_id,
        pharmacist_name=invoice.pharmacist.name,
        subtotal=invoice.subtotal,
        tax_total=invoice.tax_total,
        discount=invoice.discount,
        grand_total=invoice.grand_total,
        refunded_total=refunded_total,
        net_total=net_total,
        payment_method=invoice.payment_method,
        created_at=invoice.created_at,
    )


def to_invoice_detail(invoice: Invoice) -> InvoiceDetailResponse:
    """Map an Invoice ORM model (with pharmacist, items, batches, refunds loaded) to detail schema."""
    refunded_total = _refunded_total_for_invoice(invoice)
    net_total = max(Decimal("0.00"), _money(invoice.grand_total - refunded_total))
    return InvoiceDetailResponse(
        id=invoice.id,
        invoice_number=invoice.invoice_number,
        customer_name=invoice.customer_name,
        customer_phone=invoice.customer_phone,
        pharmacist_id=invoice.pharmacist_id,
        pharmacist_name=invoice.pharmacist.name,
        subtotal=invoice.subtotal,
        tax_total=invoice.tax_total,
        discount=invoice.discount,
        grand_total=invoice.grand_total,
        refunded_total=refunded_total,
        net_total=net_total,
        payment_method=invoice.payment_method,
        created_at=invoice.created_at,
        items=[
            InvoiceItemResponse(
                id=line.id,
                item_id=line.item_id,
                sku=line.item.sku,
                item_name=line.item.name,
                unit=line.item.unit,
                batch_id=line.batch_id,
                batch_number=line.batch.batch_number,
                expiry_date=line.batch.expiry_date,
                quantity=line.quantity,
                refunded_quantity=(
                    refunded_qty := sum(r.quantity for r in line.refund_items)
                ),
                remaining_quantity=max(0, line.quantity - refunded_qty),
                unit_price=line.unit_price,
                tax_amount=line.tax_amount,
                line_total=line.line_total,
            )
            for line in invoice.items
        ],
        refunds=[to_refund_response(r) for r in invoice.refunds],
    )


def get_invoice_or_404(db: Session, invoice_id: int) -> Invoice:
    """Fetch an invoice with pharmacist, line item/batch, and refund relations or raise 404."""
    stmt = (
        select(Invoice)
        .options(
            joinedload(Invoice.pharmacist),
            selectinload(Invoice.items).joinedload(InvoiceItem.item),
            selectinload(Invoice.items).joinedload(InvoiceItem.batch),
            selectinload(Invoice.items).selectinload(InvoiceItem.refund_items),
            selectinload(Invoice.refunds).joinedload(SalesRefund.invoice),
            selectinload(Invoice.refunds).joinedload(SalesRefund.processor),
            selectinload(Invoice.refunds)
            .selectinload(SalesRefund.items)
            .joinedload(SalesRefundItem.item),
            selectinload(Invoice.refunds)
            .selectinload(SalesRefund.items)
            .joinedload(SalesRefundItem.batch),
        )
        .where(Invoice.id == invoice_id)
    )
    invoice = db.execute(stmt).scalar_one_or_none()
    if invoice is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found")
    return invoice


def create_fefo_invoice(
    db: Session,
    payload: InvoiceCreateRequest,
    current_user: User,
) -> InvoiceDetailResponse:
    """Create a sales invoice inside an atomic transaction with FEFO batch locking."""
    qty_by_item: dict[int, int] = {}
    for line in payload.items:
        qty_by_item[line.item_id] = qty_by_item.get(line.item_id, 0) + line.quantity

    ordered_item_ids = list(qty_by_item.keys())
    sorted_item_ids = sorted(ordered_item_ids)
    today = date.today()

    try:
        items_map = {
            item.id: item
            for item in db.execute(select(Item).where(Item.id.in_(sorted_item_ids))).scalars().all()
        }
        missing_ids = [item_id for item_id in ordered_item_ids if item_id not in items_map]
        if missing_ids:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Item(s) not found: {', '.join(str(i) for i in missing_ids)}",
            )

        sellable_store_ids = (
            db.execute(
                select(Store.id).where(
                    Store.is_sellable.is_(True),
                    Store.is_active.is_(True),
                )
            )
            .scalars()
            .all()
        )
        if not sellable_store_ids:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No active sellable Pharmacy Store is configured",
            )

        locked_batches = (
            db.execute(
                select(StockBatch)
                .where(
                    StockBatch.store_id.in_(sellable_store_ids),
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
        for batch in locked_batches:
            batches_by_item[batch.item_id].append(batch)

        invoice_lines: list[InvoiceItem] = []
        stock_movements: list[tuple[int, int, int, int, int]] = []
        subtotal = Decimal("0.00")
        tax_total = Decimal("0.00")

        for item_id in ordered_item_ids:
            item = items_map[item_id]
            qty_needed = qty_by_item[item_id]
            candidate_batches = batches_by_item.get(item_id, [])
            available = sum(batch.quantity for batch in candidate_batches)

            if available < qty_needed:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Insufficient non-expired stock for '{item.name}' (SKU {item.sku}): "
                        f"requested {qty_needed}, available {available}"
                    ),
                )

            remaining = qty_needed
            for batch in candidate_batches:
                if remaining <= 0:
                    break
                take = min(batch.quantity, remaining)
                before_qty = batch.quantity
                after_qty = before_qty - take
                batch.quantity = after_qty
                remaining -= take

                unit_price = _money(item.sale_price)
                line_subtotal = _money(unit_price * take)
                tax_amount = _money(line_subtotal * item.tax_percent / Decimal("100"))
                line_total = _money(line_subtotal + tax_amount)

                subtotal += line_subtotal
                tax_total += tax_amount

                stock_movements.append((item.id, batch.id, -take, before_qty, after_qty))
                invoice_lines.append(
                    InvoiceItem(
                        item_id=item.id,
                        batch_id=batch.id,
                        quantity=take,
                        unit_price=unit_price,
                        tax_amount=tax_amount,
                        line_total=line_total,
                    )
                )

        subtotal = _money(subtotal)
        tax_total = _money(tax_total)
        discount = _money(payload.discount)
        gross_total = _money(subtotal + tax_total)

        if discount > gross_total:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Discount cannot exceed subtotal plus tax",
            )

        grand_total = _money(gross_total - discount)

        invoice = Invoice(
            invoice_number=f"TMP-{uuid4().hex[:24]}",
            customer_name=payload.customer_name,
            customer_phone=payload.customer_phone,
            pharmacist_id=current_user.id,
            subtotal=subtotal,
            tax_total=tax_total,
            discount=discount,
            grand_total=grand_total,
            payment_method=payload.payment_method,
        )
        db.add(invoice)
        db.flush()

        invoice.invoice_number = f"INV-{today.strftime('%Y%m%d')}-{invoice.id:05d}"
        for line in invoice_lines:
            line.invoice_id = invoice.id
            db.add(line)

        for item_id, batch_id, delta, before_qty, after_qty in stock_movements:
            record_stock_event(
                db,
                item_id=item_id,
                batch_id=batch_id,
                performed_by=current_user.id,
                event_type=StockEventType.SALE,
                quantity_delta=delta,
                quantity_before=before_qty,
                quantity_after=after_qty,
                reference=invoice.invoice_number,
                notes=f"POS sale ({invoice.customer_name})",
            )

        db.commit()
    except Exception:
        db.rollback()
        raise

    return to_invoice_detail(get_invoice_or_404(db, invoice.id))
