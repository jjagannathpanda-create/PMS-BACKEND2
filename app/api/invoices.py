from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.invoice import Invoice
from app.models.user import User
from app.schemas.invoice import (
    InvoiceCreateRequest,
    InvoiceDetailResponse,
    InvoiceSummaryResponse,
    InvoiceUpdateRequest,
    SalesRefundCreateRequest,
    SalesRefundResponse,
)
from app.services.billing_service import (
    create_fefo_invoice,
    get_invoice_or_404,
    local_date_range,
    to_invoice_detail,
    to_invoice_summary,
)
from app.services.pdf_service import build_invoice_pdf, build_refund_pdf
from app.services.refund_service import (
    create_sales_refund,
    get_invoice_refund_or_404,
    list_invoice_refunds,
)

router = APIRouter(prefix="/api/invoices", tags=["Invoices & POS"])


@router.post("", response_model=InvoiceDetailResponse, status_code=status.HTTP_201_CREATED)
def create_invoice(
    payload: InvoiceCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> InvoiceDetailResponse:
    """Create a sales invoice using server-side pricing and FEFO batch deduction."""
    return create_fefo_invoice(db=db, payload=payload, current_user=current_user)


@router.get("", response_model=list[InvoiceSummaryResponse])
def list_invoices(
    q: str | None = Query(default=None, description="Search by invoice number, customer name, or phone"),
    start_date: date | None = Query(default=None, description="Filter from date (YYYY-MM-DD)"),
    end_date: date | None = Query(default=None, description="Filter up to date (YYYY-MM-DD)"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> list[InvoiceSummaryResponse]:
    """List sales invoices ordered newest-first with optional search and date filters."""
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="start_date cannot be after end_date",
        )

    stmt = (
        select(Invoice)
        .options(
            joinedload(Invoice.pharmacist),
            selectinload(Invoice.refunds),
        )
        .order_by(Invoice.created_at.desc(), Invoice.id.desc())
    )

    if q and q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Invoice.invoice_number.ilike(pattern),
                Invoice.customer_name.ilike(pattern),
                Invoice.customer_phone.ilike(pattern),
            )
        )

    if start_date or end_date:
        eff_start = start_date or date(1970, 1, 1)
        eff_end = end_date or date(2999, 12, 31)
        start_dt, end_exclusive_dt = local_date_range(eff_start, eff_end)
        if start_date:
            stmt = stmt.where(Invoice.created_at >= start_dt)
        if end_date:
            stmt = stmt.where(Invoice.created_at < end_exclusive_dt)

    invoices = db.execute(stmt.offset(offset).limit(limit)).scalars().all()
    return [to_invoice_summary(inv) for inv in invoices]


@router.get("/{invoice_id}", response_model=InvoiceDetailResponse)
def get_invoice(
    invoice_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> InvoiceDetailResponse:
    """Fetch full invoice details including batch-level line items."""
    invoice = get_invoice_or_404(db, invoice_id)
    return to_invoice_detail(invoice)


@router.patch("/{invoice_id}", response_model=InvoiceDetailResponse)
def update_invoice_customer(
    invoice_id: int,
    payload: InvoiceUpdateRequest,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> InvoiceDetailResponse:
    """Update customer name or phone on an existing invoice without altering billed items."""
    invoice = get_invoice_or_404(db, invoice_id)

    if "customer_name" in payload.model_fields_set and payload.customer_name is not None:
        invoice.customer_name = payload.customer_name
    if "customer_phone" in payload.model_fields_set:
        invoice.customer_phone = payload.customer_phone

    db.commit()
    return to_invoice_detail(get_invoice_or_404(db, invoice_id))


@router.get("/{invoice_id}/pdf")
def download_invoice_pdf(
    invoice_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> StreamingResponse:
    """Generate and stream an A4 PDF copy of the invoice."""
    invoice = get_invoice_or_404(db, invoice_id)
    pdf_stream = build_invoice_pdf(invoice)
    return StreamingResponse(
        pdf_stream,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{invoice.invoice_number}.pdf"'},
    )


@router.post(
    "/{invoice_id}/refunds",
    response_model=SalesRefundResponse,
    status_code=status.HTTP_201_CREATED,
)
def process_invoice_refund(
    invoice_id: int,
    payload: SalesRefundCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> SalesRefundResponse:
    """Create a full or partial sales refund with batch-exact restock option (Admin & Pharmacist)."""
    return create_sales_refund(
        db=db,
        invoice_id=invoice_id,
        payload=payload,
        current_user=current_user,
    )


@router.get("/{invoice_id}/refunds", response_model=list[SalesRefundResponse])
def get_invoice_refunds(
    invoice_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> list[SalesRefundResponse]:
    """List all refunds recorded against a specific invoice."""
    return list_invoice_refunds(db=db, invoice_id=invoice_id)


@router.get("/{invoice_id}/refunds/{refund_id}/pdf")
def download_refund_pdf(
    invoice_id: int,
    refund_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> StreamingResponse:
    """Generate and stream an A4 Refund Bill PDF showing only the refunded items and amount."""
    refund = get_invoice_refund_or_404(db=db, invoice_id=invoice_id, refund_id=refund_id)
    pdf_stream = build_refund_pdf(refund)
    return StreamingResponse(
        pdf_stream,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{refund.refund_number}.pdf"'},
    )
