from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_roles
from app.core.database import get_db
from app.models.user import User, UserRole
from app.schemas.vendor import VendorCreateRequest, VendorResponse, VendorUpdateRequest
from app.services.vendor_service import (
    create_vendor,
    delete_vendor,
    list_vendors,
    update_vendor,
)

router = APIRouter(prefix="/api/vendors", tags=["Vendors"])


@router.get("", response_model=list[VendorResponse])
def get_vendors(
    q: str | None = Query(default=None, description="Search by vendor code, name, phone, or GSTIN"),
    active_only: bool = Query(default=False),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> list[VendorResponse]:
    """List wholesale vendors (Admin & Pharmacist)."""
    return list_vendors(db=db, q=q, active_only=active_only)


@router.post("", response_model=VendorResponse, status_code=status.HTTP_201_CREATED)
def add_vendor(
    payload: VendorCreateRequest,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> VendorResponse:
    """Create a new wholesale vendor (Admin only)."""
    return create_vendor(db=db, payload=payload)


@router.patch("/{vendor_id}", response_model=VendorResponse)
def edit_vendor(
    vendor_id: int,
    payload: VendorUpdateRequest,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> VendorResponse:
    """Update a vendor's details (Admin only)."""
    return update_vendor(db=db, vendor_id=vendor_id, payload=payload)


@router.delete("/{vendor_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_vendor(
    vendor_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> Response:
    """Delete an unused vendor (Admin only)."""
    delete_vendor(db=db, vendor_id=vendor_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
