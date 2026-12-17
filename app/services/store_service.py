from datetime import date

from fastapi import HTTPException, status
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.models.item import Item, StockBatch
from app.models.stock_event import StockEventType
from app.models.store import Store
from app.models.user import User
from app.schemas.store import (
    StoreResponse,
    WarehouseBatchResponse,
    WarehouseStockAddRequest,
)
from app.services.billing_utils import round_money
from app.services.stock_event_service import record_stock_event

PHARMACY_STORE_CODE = "PHARMACY"
WAREHOUSE_STORE_CODE = "WAREHOUSE"


def get_store_by_code(db: Session, code: str) -> Store:
    """Fetch an active Store by its canonical code or raise 404."""
    store = db.execute(select(Store).where(Store.code == code.upper())).scalar_one_or_none()
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Store '{code}' not found. Run database migrations first.",
        )
    return store


def get_store_or_404(db: Session, store_id: int) -> Store:
    """Fetch a Store by ID or raise 404."""
    store = db.get(Store, store_id)
    if store is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Store not found")
    return store


def list_stores_with_stats(db: Session) -> list[StoreResponse]:
    """Return all stores along with live non-expired stock unit, SKU, and batch counts."""
    today = date.today()
    stmt = (
        select(
            Store,
            func.coalesce(func.sum(StockBatch.quantity), 0).label("total_units"),
            func.count(func.distinct(StockBatch.item_id)).label("sku_count"),
            func.count(StockBatch.id).label("batch_count"),
        )
        .outerjoin(
            StockBatch,
            and_(
                StockBatch.store_id == Store.id,
                StockBatch.expiry_date > today,
                StockBatch.quantity > 0,
            ),
        )
        .group_by(Store.id)
        .order_by(Store.is_sellable.desc(), Store.id.asc())
    )
    rows = db.execute(stmt).all()
    return [
        StoreResponse(
            id=store.id,
            code=store.code,
            name=store.name,
            store_type=store.store_type,
            is_sellable=store.is_sellable,
            is_active=store.is_active,
            address=store.address,
            total_units=int(total_units or 0),
            sku_count=int(sku_count or 0),
            batch_count=int(batch_count or 0),
            created_at=store.created_at,
            updated_at=store.updated_at,
        )
        for store, total_units, sku_count, batch_count in rows
    ]


def list_store_batches(
    db: Session,
    *,
    store_code: str = WAREHOUSE_STORE_CODE,
    q: str | None = None,
    include_zero: bool = False,
) -> list[WarehouseBatchResponse]:
    """List batches held in a specific store (defaults to Warehouse) sorted by medicine & FEFO."""
    store = get_store_by_code(db, store_code)
    stmt = (
        select(StockBatch)
        .join(Item, StockBatch.item_id == Item.id)
        .options(joinedload(StockBatch.item), joinedload(StockBatch.store))
        .where(StockBatch.store_id == store.id)
        .order_by(Item.name.asc(), StockBatch.expiry_date.asc(), StockBatch.id.asc())
    )
    if not include_zero:
        stmt = stmt.where(StockBatch.quantity > 0)

    if q and q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Item.sku.ilike(pattern),
                Item.name.ilike(pattern),
                Item.generic_name.ilike(pattern),
                StockBatch.batch_number.ilike(pattern),
            )
        )

    batches = db.execute(stmt).scalars().all()
    return [
        WarehouseBatchResponse(
            id=b.id,
            store_id=b.store_id,
            store_code=b.store.code,
            store_name=b.store.name,
            item_id=b.item_id,
            sku=b.item.sku,
            item_name=b.item.name,
            generic_name=b.item.generic_name,
            unit=b.item.unit,
            batch_number=b.batch_number,
            expiry_date=b.expiry_date,
            quantity=b.quantity,
            purchase_price=b.purchase_price,
            updated_at=b.updated_at,
        )
        for b in batches
    ]


def add_stock_to_warehouse(
    db: Session,
    payload: WarehouseStockAddRequest,
    current_user: User,
) -> WarehouseBatchResponse:
    """Atomically add or increment a medicine batch inside the Warehouse store."""
    try:
        warehouse = get_store_by_code(db, WAREHOUSE_STORE_CODE)
        item = db.get(Item, payload.item_id)
        if item is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Medicine not found"
            )

        batch = (
            db.execute(
                select(StockBatch)
                .where(
                    StockBatch.store_id == warehouse.id,
                    StockBatch.item_id == item.id,
                    StockBatch.batch_number == payload.batch_number,
                )
                .with_for_update()
            )
            .scalar_one_or_none()
        )

        if batch is None:
            before_qty = 0
            batch = StockBatch(
                store_id=warehouse.id,
                item_id=item.id,
                batch_number=payload.batch_number,
                expiry_date=payload.expiry_date,
                quantity=payload.quantity,
                purchase_price=round_money(payload.purchase_price),
            )
            db.add(batch)
            db.flush()
        else:
            before_qty = batch.quantity
            batch.quantity = before_qty + payload.quantity
            batch.expiry_date = payload.expiry_date
            if payload.purchase_price > 0:
                batch.purchase_price = round_money(payload.purchase_price)

        record_stock_event(
            db,
            store_id=warehouse.id,
            item_id=item.id,
            batch_id=batch.id,
            performed_by=current_user.id,
            event_type=StockEventType.STOCK_IN,
            quantity_delta=payload.quantity,
            quantity_before=before_qty,
            quantity_after=batch.quantity,
            reference="WH-DIRECT-IN",
            notes=payload.notes or "Direct stock entry into Warehouse",
        )
        db.commit()
        db.refresh(batch)
        return WarehouseBatchResponse(
            id=batch.id,
            store_id=warehouse.id,
            store_code=warehouse.code,
            store_name=warehouse.name,
            item_id=item.id,
            sku=item.sku,
            item_name=item.name,
            generic_name=item.generic_name,
            unit=item.unit,
            batch_number=batch.batch_number,
            expiry_date=batch.expiry_date,
            quantity=batch.quantity,
            purchase_price=batch.purchase_price,
            updated_at=batch.updated_at,
        )
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
