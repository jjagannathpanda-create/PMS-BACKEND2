from datetime import date, timedelta

from fastapi import APIRouter, Depends, File, Query, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session, joinedload

from app.api.deps import get_current_user, require_roles
from app.core.database import get_db
from app.models.import_log import ImportLog
from app.models.item import Item, StockBatch
from app.models.stock_event import StockEventType
from app.models.store import Store
from app.models.user import User, UserRole
from app.schemas.item import StockBatchResponse
from app.schemas.stock import (
    BatchExpiryAlert,
    ExcelImportSummary,
    ImportLogResponse,
    LowStockAlert,
    StockAdjustmentRequest,
    StockAlertsResponse,
    StockEventResponse,
)
from app.services.excel_service import (
    STOCK_UPDATE_HEADERS,
    STOCK_UPDATE_SAMPLE,
    build_xlsx_template,
    process_stock_import,
)
from app.services.stock_event_service import (
    adjust_stock_batch,
    build_stock_events_excel,
    list_stock_events,
)

router = APIRouter(prefix="/api", tags=["Stock & Imports"])

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get("/stock/template")
def download_stock_template(
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> StreamingResponse:
    """Download a formatted .xlsx template for batch stock updates (Admin only)."""
    stream = build_xlsx_template("StockUpdate", STOCK_UPDATE_HEADERS, STOCK_UPDATE_SAMPLE)
    return StreamingResponse(
        stream,
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": 'attachment; filename="stock_update_template.xlsx"'},
    )


@router.post("/stock/import", response_model=ExcelImportSummary)
def import_stock_from_excel(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
) -> ExcelImportSummary:
    """Upload a Stock Update .xlsx sheet to add or adjust batch quantities (Admin only)."""
    return process_stock_import(db=db, upload=file, current_user=current_user)


@router.get("/stock/alerts", response_model=StockAlertsResponse)
def get_stock_alerts(
    days: int = Query(default=30, ge=1, le=365, description="Near-expiry lookahead window in days"),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> StockAlertsResponse:
    """Return low-stock items, expiring-soon batches, and already-expired batches."""
    today = date.today()
    cutoff_date = today + timedelta(days=days)

    low_stock_stmt = (
        select(
            Item.id,
            Item.sku,
            Item.name,
            Item.unit,
            Item.reorder_level,
            func.coalesce(func.sum(StockBatch.quantity), 0).label("total_stock"),
        )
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
        .order_by(func.coalesce(func.sum(StockBatch.quantity), 0).asc(), Item.name.asc())
    )

    low_stock_items = [
        LowStockAlert(
            item_id=row.id,
            sku=row.sku,
            name=row.name,
            unit=row.unit,
            reorder_level=row.reorder_level,
            total_stock=int(row.total_stock or 0),
        )
        for row in db.execute(low_stock_stmt).all()
    ]

    batch_stmt = (
        select(StockBatch, Item.sku, Item.name)
        .join(Item, StockBatch.item_id == Item.id)
        .options(joinedload(StockBatch.store))
        .where(StockBatch.quantity > 0, StockBatch.expiry_date <= cutoff_date)
        .order_by(StockBatch.expiry_date.asc())
    )

    expiring_soon: list[BatchExpiryAlert] = []
    expired: list[BatchExpiryAlert] = []

    for batch, sku, item_name in db.execute(batch_stmt).all():
        alert = BatchExpiryAlert(
            batch_id=batch.id,
            store_id=batch.store_id,
            store_code=batch.store.code if batch.store else None,
            store_name=batch.store.name if batch.store else None,
            item_id=batch.item_id,
            sku=sku,
            item_name=item_name,
            batch_number=batch.batch_number,
            expiry_date=batch.expiry_date,
            quantity=batch.quantity,
        )
        if batch.expiry_date <= today:
            expired.append(alert)
        else:
            expiring_soon.append(alert)

    return StockAlertsResponse(
        low_stock_items=low_stock_items,
        expiring_soon_batches=expiring_soon,
        expired_batches=expired,
    )


@router.get("/imports/logs", response_model=list[ImportLogResponse])
def list_import_logs(
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> list[ImportLogResponse]:
    """List recent Excel import audit records (Admin only)."""
    stmt = (
        select(ImportLog, User.name.label("uploaded_by_name"))
        .join(User, ImportLog.uploaded_by == User.id)
        .order_by(ImportLog.created_at.desc(), ImportLog.id.desc())
        .limit(limit)
    )
    rows = db.execute(stmt).all()
    return [
        ImportLogResponse(
            id=log.id,
            uploaded_by=log.uploaded_by,
            uploaded_by_name=uploaded_by_name,
            import_type=log.import_type,
            filename=log.filename,
            total_rows=log.total_rows,
            success_rows=log.success_rows,
            failed_rows=log.failed_rows,
            errors_json=log.errors_json,
            created_at=log.created_at,
        )
        for log, uploaded_by_name in rows
    ]


@router.post("/stock/adjust", response_model=StockBatchResponse)
def adjust_batch_stock(
    payload: StockAdjustmentRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
) -> StockBatchResponse:
    """Manually adjust batch quantity or dispose expired stock (Admin only)."""
    return adjust_stock_batch(db=db, payload=payload, current_user=current_user)


@router.get("/stock/events", response_model=list[StockEventResponse])
def get_stock_events(
    start_date: date | None = Query(default=None, description="Start date (YYYY-MM-DD)"),
    end_date: date | None = Query(default=None, description="End date (YYYY-MM-DD)"),
    event_type: StockEventType | None = Query(default=None, description="Filter by stock event type"),
    store_code: str | None = Query(default=None, description="Filter by store code (PHARMACY or WAREHOUSE)"),
    q: str | None = Query(default=None, description="Search SKU, medicine, batch, reference, or notes"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> list[StockEventResponse]:
    """List stock movement ledger events (Admin & Pharmacist)."""
    return list_stock_events(
        db=db,
        start_date=start_date,
        end_date=end_date,
        event_type=event_type,
        store_code=store_code,
        q=q,
        limit=limit,
        offset=offset,
    )


@router.get("/stock/events/export")
def export_stock_events_excel(
    start_date: date | None = Query(default=None, description="Start date (YYYY-MM-DD)"),
    end_date: date | None = Query(default=None, description="End date (YYYY-MM-DD)"),
    event_type: StockEventType | None = Query(default=None, description="Filter by stock event type"),
    store_code: str | None = Query(default=None, description="Filter by store code (PHARMACY or WAREHOUSE)"),
    q: str | None = Query(default=None, description="Search SKU, medicine, batch, reference, or notes"),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> StreamingResponse:
    """Download a sanitized .xlsx Stock Event Report (Admin & Pharmacist)."""
    stream = build_stock_events_excel(
        db=db,
        start_date=start_date,
        end_date=end_date,
        event_type=event_type,
        store_code=store_code,
        q=q,
    )
    return StreamingResponse(
        stream,
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": 'attachment; filename="stock_event_report.xlsx"'},
    )
