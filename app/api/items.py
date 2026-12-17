from datetime import date

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import get_current_user, require_roles
from app.core.database import get_db
from app.models.goods_receipt import GoodsReceiptItem
from app.models.invoice import InvoiceItem
from app.models.item import Item, StockBatch
from app.models.purchase_order import PurchaseOrderItem
from app.models.refund import SalesRefundItem
from app.models.requisition import PurchaseRequisitionItem
from app.models.stock_event import StockEvent
from app.models.store import Store
from app.models.user import User, UserRole
from app.schemas.item import (
    ItemCreateRequest,
    ItemDetailResponse,
    ItemSummaryResponse,
    ItemUpdateRequest,
    StockBatchResponse,
)
from app.schemas.stock import ExcelImportSummary
from app.services.excel_service import (
    ITEM_MASTER_HEADERS,
    ITEM_MASTER_SAMPLE,
    build_xlsx_template,
    process_item_master_import,
)

router = APIRouter(prefix="/api/items", tags=["Item Master"])

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _compute_item_stock_stats(item: Item, today: date) -> tuple[int, date | None]:
    valid_batches = [b for b in item.batches if b.expiry_date > today and b.quantity > 0]
    total_stock = sum(b.quantity for b in valid_batches)
    earliest_expiry = min((b.expiry_date for b in valid_batches), default=None)
    return total_stock, earliest_expiry


def _to_item_summary(
    item: Item,
    total_stock: int,
    earliest_expiry: date | None,
) -> ItemSummaryResponse:
    return ItemSummaryResponse(
        id=item.id,
        sku=item.sku,
        name=item.name,
        generic_name=item.generic_name,
        category=item.category,
        manufacturer=item.manufacturer,
        unit=item.unit,
        mrp=item.mrp,
        sale_price=item.sale_price,
        tax_percent=item.tax_percent,
        reorder_level=item.reorder_level,
        total_stock=total_stock,
        earliest_expiry=earliest_expiry,
        is_low_stock=total_stock <= item.reorder_level,
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


@router.get("/template")
def download_item_master_template(
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> StreamingResponse:
    """Download a formatted .xlsx template for Item Master uploads (Admin only)."""
    stream = build_xlsx_template("ItemMaster", ITEM_MASTER_HEADERS, ITEM_MASTER_SAMPLE)
    return StreamingResponse(
        stream,
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": 'attachment; filename="item_master_template.xlsx"'},
    )


@router.post("/import", response_model=ExcelImportSummary)
def import_items_from_excel(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
) -> ExcelImportSummary:
    """Upload an Item Master .xlsx sheet to insert or update products (Admin only)."""
    return process_item_master_import(db=db, upload=file, current_user=current_user)


@router.post("", response_model=ItemSummaryResponse, status_code=status.HTTP_201_CREATED)
def create_item(
    payload: ItemCreateRequest,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> ItemSummaryResponse:
    """Create a single Item Master medicine manually (Admin only)."""
    existing = db.execute(select(Item).where(Item.sku == payload.sku)).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A medicine with SKU '{payload.sku}' already exists",
        )

    item = Item(
        sku=payload.sku,
        name=payload.name,
        generic_name=payload.generic_name,
        category=payload.category,
        manufacturer=payload.manufacturer,
        unit=payload.unit,
        mrp=payload.mrp,
        sale_price=payload.sale_price,
        tax_percent=payload.tax_percent,
        reorder_level=payload.reorder_level,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return _to_item_summary(item, total_stock=0, earliest_expiry=None)


@router.get("", response_model=list[ItemSummaryResponse])
def list_items(
    q: str | None = Query(default=None, description="Search by SKU, name, or generic name"),
    store_code: str | None = Query(default=None, description="Filter stock totals by store code (PHARMACY or WAREHOUSE)"),
    sellable_only: bool = Query(default=False, description="Sum only sellable store stock (used by POS)"),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> list[ItemSummaryResponse]:
    """Search and list Item Master products with live non-expired stock totals."""
    today = date.today()
    join_conditions = [
        StockBatch.item_id == Item.id,
        StockBatch.expiry_date > today,
        StockBatch.quantity > 0,
    ]
    if store_code and store_code.strip():
        target_store_id = db.execute(
            select(Store.id).where(Store.code == store_code.strip().upper())
        ).scalar_one_or_none()
        if target_store_id is None:
            join_conditions.append(StockBatch.store_id == -1)
        else:
            join_conditions.append(StockBatch.store_id == target_store_id)
    elif sellable_only:
        sellable_ids = (
            db.execute(
                select(Store.id).where(Store.is_sellable.is_(True), Store.is_active.is_(True))
            )
            .scalars()
            .all()
        )
        if sellable_ids:
            join_conditions.append(StockBatch.store_id.in_(sellable_ids))
        else:
            join_conditions.append(StockBatch.store_id == -1)

    valid_stock_join = and_(*join_conditions)

    stmt = (
        select(
            Item,
            func.coalesce(func.sum(StockBatch.quantity), 0).label("total_stock"),
            func.min(StockBatch.expiry_date).label("earliest_expiry"),
        )
        .outerjoin(StockBatch, valid_stock_join)
        .group_by(Item.id)
        .order_by(Item.name.asc())
    )

    if q and q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Item.sku.ilike(pattern),
                Item.name.ilike(pattern),
                Item.generic_name.ilike(pattern),
            )
        )

    rows = db.execute(stmt).all()
    return [
        _to_item_summary(item, int(total_stock or 0), earliest_expiry)
        for item, total_stock, earliest_expiry in rows
    ]


@router.get("/{item_id}", response_model=ItemDetailResponse)
def get_item_detail(
    item_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> ItemDetailResponse:
    """Fetch a single Item Master product and all its batches sorted by FEFO order."""
    stmt = (
        select(Item)
        .options(selectinload(Item.batches).joinedload(StockBatch.store))
        .where(Item.id == item_id)
    )
    item = db.execute(stmt).scalar_one_or_none()
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")

    today = date.today()
    sorted_batches = sorted(item.batches, key=lambda b: b.expiry_date)
    total_stock, earliest_expiry = _compute_item_stock_stats(item, today)

    return ItemDetailResponse(
        id=item.id,
        sku=item.sku,
        name=item.name,
        generic_name=item.generic_name,
        category=item.category,
        manufacturer=item.manufacturer,
        unit=item.unit,
        mrp=item.mrp,
        sale_price=item.sale_price,
        tax_percent=item.tax_percent,
        reorder_level=item.reorder_level,
        total_stock=total_stock,
        earliest_expiry=earliest_expiry,
        is_low_stock=total_stock <= item.reorder_level,
        created_at=item.created_at,
        updated_at=item.updated_at,
        batches=[
            StockBatchResponse(
                id=b.id,
                store_id=b.store_id,
                store_code=b.store.code if b.store else None,
                store_name=b.store.name if b.store else None,
                item_id=b.item_id,
                batch_number=b.batch_number,
                expiry_date=b.expiry_date,
                quantity=b.quantity,
                purchase_price=b.purchase_price,
                updated_at=b.updated_at,
            )
            for b in sorted_batches
        ],
    )


@router.patch("/{item_id}", response_model=ItemSummaryResponse)
def update_item(
    item_id: int,
    payload: ItemUpdateRequest,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> ItemSummaryResponse:
    """Update a single Item Master medicine (Admin only)."""
    item = (
        db.execute(select(Item).options(selectinload(Item.batches)).where(Item.id == item_id))
        .scalar_one_or_none()
    )
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")

    if "sku" in payload.model_fields_set and payload.sku is not None and payload.sku != item.sku:
        duplicate = db.execute(
            select(Item).where(Item.sku == payload.sku, Item.id != item_id)
        ).scalar_one_or_none()
        if duplicate is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"A medicine with SKU '{payload.sku}' already exists",
            )
        item.sku = payload.sku

    for field in (
        "name",
        "generic_name",
        "category",
        "manufacturer",
        "unit",
        "mrp",
        "sale_price",
        "tax_percent",
        "reorder_level",
    ):
        if field in payload.model_fields_set:
            val = getattr(payload, field)
            if field in ("name", "unit", "mrp", "sale_price", "tax_percent", "reorder_level") and val is None:
                continue
            setattr(item, field, val)

    db.commit()
    db.refresh(item)
    total_stock, earliest_expiry = _compute_item_stock_stats(item, date.today())
    return _to_item_summary(item, total_stock, earliest_expiry)


@router.delete("/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_item(
    item_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> Response:
    """Delete an unused Item Master medicine (Admin only)."""
    item = (
        db.execute(select(Item).options(selectinload(Item.batches)).where(Item.id == item_id))
        .scalar_one_or_none()
    )
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")

    if any(b.quantity > 0 for b in item.batches):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot delete medicine while batches still have positive stock",
        )

    referenced_models = [
        InvoiceItem,
        SalesRefundItem,
        PurchaseRequisitionItem,
        PurchaseOrderItem,
        GoodsReceiptItem,
        StockEvent,
    ]
    for model in referenced_models:
        in_use = db.execute(select(model.id).where(model.item_id == item_id).limit(1)).scalar_one_or_none()
        if in_use is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot delete medicine with existing sales, refund, procurement, or stock history",
            )

    db.delete(item)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
