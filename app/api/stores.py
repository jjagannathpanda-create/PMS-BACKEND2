from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_roles
from app.core.database import get_db
from app.models.user import User, UserRole
from app.schemas.store import (
    StoreResponse,
    WarehouseBatchResponse,
    WarehouseStockAddRequest,
)
from app.services.store_service import (
    WAREHOUSE_STORE_CODE,
    add_stock_to_warehouse,
    list_store_batches,
    list_stores_with_stats,
)

router = APIRouter(prefix="/api/stores", tags=["Stores & Warehouse"])


@router.get("", response_model=list[StoreResponse])
def get_stores(
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> list[StoreResponse]:
    """List connected stores (Pharmacy Store & Warehouse) with live stock counts."""
    return list_stores_with_stats(db)


@router.get("/warehouse/batches", response_model=list[WarehouseBatchResponse])
def get_warehouse_batches(
    q: str | None = Query(default=None, description="Search SKU, medicine, or batch number"),
    include_zero: bool = Query(default=False),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> list[WarehouseBatchResponse]:
    """List medicine batches currently stored inside the Warehouse."""
    return list_store_batches(
        db,
        store_code=WAREHOUSE_STORE_CODE,
        q=q,
        include_zero=include_zero,
    )


@router.post(
    "/warehouse/stock",
    response_model=WarehouseBatchResponse,
    status_code=status.HTTP_201_CREATED,
)
def add_warehouse_stock(
    payload: WarehouseStockAddRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
) -> WarehouseBatchResponse:
    """Add or top-up a medicine batch directly in the Warehouse (Admin only)."""
    return add_stock_to_warehouse(db=db, payload=payload, current_user=current_user)
