from datetime import date, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.api.deps import get_current_user, require_roles
from app.core.database import get_db
from app.models.invoice import Invoice
from app.models.item import Item, StockBatch
from app.models.refund import SalesRefund
from app.models.store import Store
from app.models.transfer import StockTransfer, TransferStatus
from app.models.user import User, UserRole
from app.schemas.invoice import SalesRefundResponse
from app.schemas.report import DashboardMetricsResponse
from app.services.billing_service import local_date_range, to_invoice_summary
from app.services.billing_utils import round_money
from app.services.excel_service import build_daily_sales_report
from app.services.refund_service import list_recent_refunds

router = APIRouter(prefix="/api/reports", tags=["Reports"])

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get("/dashboard", response_model=DashboardMetricsResponse)
def get_dashboard_metrics(
    days: int = Query(default=30, ge=1, le=365, description="Near-expiry lookahead window in days"),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> DashboardMetricsResponse:
    """Return today's sales summary, stock health counts, and recent invoices."""
    today = date.today()
    cutoff_date = today + timedelta(days=days)
    start_dt, end_exclusive_dt = local_date_range(today, today)

    today_sales_row = db.execute(
        select(
            func.coalesce(func.sum(Invoice.grand_total), 0).label("sales_total"),
            func.count(Invoice.id).label("invoice_count"),
        ).where(Invoice.created_at >= start_dt, Invoice.created_at < end_exclusive_dt)
    ).one()

    today_refunds_total = Decimal(
        db.execute(
            select(func.coalesce(func.sum(SalesRefund.refund_total), 0)).where(
                SalesRefund.created_at >= start_dt,
                SalesRefund.created_at < end_exclusive_dt,
            )
        ).scalar_one()
        or 0
    )

    total_items = int(db.execute(select(func.count(Item.id))).scalar_one() or 0)
    total_stock_units = int(
        db.execute(
            select(func.coalesce(func.sum(StockBatch.quantity), 0)).where(
                StockBatch.expiry_date > today,
                StockBatch.quantity > 0,
            )
        ).scalar_one()
        or 0
    )

    store_unit_rows = db.execute(
        select(Store.code, func.coalesce(func.sum(StockBatch.quantity), 0))
        .outerjoin(
            StockBatch,
            and_(
                StockBatch.store_id == Store.id,
                StockBatch.expiry_date > today,
                StockBatch.quantity > 0,
            ),
        )
        .group_by(Store.code)
    ).all()
    store_units_map = {code: int(units or 0) for code, units in store_unit_rows}
    pharmacy_stock_units = store_units_map.get("PHARMACY", 0)
    warehouse_stock_units = store_units_map.get("WAREHOUSE", 0)

    requested_transfers_count = int(
        db.execute(
            select(func.count(StockTransfer.id)).where(
                StockTransfer.status == TransferStatus.REQUESTED
            )
        ).scalar_one()
        or 0
    )
    in_transit_transfers_count = int(
        db.execute(
            select(func.count(StockTransfer.id)).where(
                StockTransfer.status == TransferStatus.IN_TRANSIT
            )
        ).scalar_one()
        or 0
    )

    low_stock_subq = (
        select(Item.id)
        .outerjoin(
            StockBatch,
            and_(
                StockBatch.item_id == Item.id,
                StockBatch.expiry_date > today,
                StockBatch.quantity > 0,
            ),
        )
        .group_by(Item.id)
        .having(func.coalesce(func.sum(StockBatch.quantity), 0) <= Item.reorder_level)
        .subquery()
    )
    low_stock_count = int(db.execute(select(func.count()).select_from(low_stock_subq)).scalar_one() or 0)

    expiring_soon_count = int(
        db.execute(
            select(func.count(StockBatch.id)).where(
                StockBatch.quantity > 0,
                StockBatch.expiry_date > today,
                StockBatch.expiry_date <= cutoff_date,
            )
        ).scalar_one()
        or 0
    )

    expired_batch_count = int(
        db.execute(
            select(func.count(StockBatch.id)).where(
                StockBatch.quantity > 0,
                StockBatch.expiry_date <= today,
            )
        ).scalar_one()
        or 0
    )

    recent_invoices = (
        db.execute(
            select(Invoice)
            .options(
                joinedload(Invoice.pharmacist),
                selectinload(Invoice.refunds),
            )
            .order_by(Invoice.created_at.desc(), Invoice.id.desc())
            .limit(5)
        )
        .scalars()
        .all()
    )

    gross_today = round_money(Decimal(today_sales_row.sales_total or 0))
    refunds_today = round_money(today_refunds_total)
    net_today = max(Decimal("0.00"), round_money(gross_today - refunds_today))

    return DashboardMetricsResponse(
        today_sales_total=gross_today,
        today_refunds_total=refunds_today,
        today_net_sales_total=net_today,
        today_invoice_count=int(today_sales_row.invoice_count or 0),
        total_items=total_items,
        total_stock_units=total_stock_units,
        pharmacy_stock_units=pharmacy_stock_units,
        warehouse_stock_units=warehouse_stock_units,
        requested_transfers_count=requested_transfers_count,
        in_transit_transfers_count=in_transit_transfers_count,
        low_stock_count=low_stock_count,
        expiring_soon_count=expiring_soon_count,
        expired_batch_count=expired_batch_count,
        recent_invoices=[to_invoice_summary(inv) for inv in recent_invoices],
    )


@router.get("/refunds", response_model=list[SalesRefundResponse])
def get_refunds_report(
    start_date: date | None = Query(default=None, description="Start date (YYYY-MM-DD)"),
    end_date: date | None = Query(default=None, description="End date (YYYY-MM-DD)"),
    q: str | None = Query(default=None, description="Search refund #, invoice #, customer, or reason"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> list[SalesRefundResponse]:
    """List sales refunds across invoices (Admin & Pharmacist)."""
    return list_recent_refunds(
        db=db,
        start_date=start_date,
        end_date=end_date,
        q=q,
        limit=limit,
        offset=offset,
    )


@router.get("/daily-sales")
def export_daily_sales_excel(
    start_date: date | None = Query(default=None, description="Start date (YYYY-MM-DD); defaults to today"),
    end_date: date | None = Query(default=None, description="End date (YYYY-MM-DD); defaults to start_date or today"),
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> StreamingResponse:
    """Download a sanitized .xlsx sales report for the selected date range (Admin only)."""
    today = date.today()
    eff_start = start_date or today
    eff_end = end_date or eff_start
    if eff_start > eff_end:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="start_date cannot be after end_date",
        )

    stream = build_daily_sales_report(db=db, start_date=eff_start, end_date=eff_end)
    filename = f"daily_sales_{eff_start.isoformat()}_to_{eff_end.isoformat()}.xlsx"
    return StreamingResponse(
        stream,
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
