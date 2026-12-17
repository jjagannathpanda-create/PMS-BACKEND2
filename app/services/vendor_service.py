from fastapi import HTTPException, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models.goods_receipt import GoodsReceipt
from app.models.purchase_order import PurchaseOrder
from app.models.vendor import Vendor
from app.schemas.vendor import VendorCreateRequest, VendorResponse, VendorUpdateRequest


def list_vendors(db: Session, q: str | None = None, active_only: bool = False) -> list[VendorResponse]:
    """List wholesale vendors filtered by optional search query and active status."""
    stmt = select(Vendor).order_by(Vendor.name.asc())
    if active_only:
        stmt = stmt.where(Vendor.is_active.is_(True))
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Vendor.code.ilike(pattern),
                Vendor.name.ilike(pattern),
                Vendor.phone.ilike(pattern),
                Vendor.gstin.ilike(pattern),
            )
        )
    vendors = db.execute(stmt).scalars().all()
    return [VendorResponse.model_validate(v) for v in vendors]


def create_vendor(db: Session, payload: VendorCreateRequest) -> VendorResponse:
    """Create a new wholesale vendor with unique code validation."""
    existing = db.execute(select(Vendor).where(Vendor.code == payload.code)).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Vendor with code '{payload.code}' already exists",
        )
    vendor = Vendor(
        code=payload.code,
        name=payload.name,
        contact_person=payload.contact_person,
        phone=payload.phone,
        email=payload.email,
        gstin=payload.gstin,
        address=payload.address,
        is_active=payload.is_active,
    )
    db.add(vendor)
    db.commit()
    db.refresh(vendor)
    return VendorResponse.model_validate(vendor)


def update_vendor(db: Session, vendor_id: int, payload: VendorUpdateRequest) -> VendorResponse:
    """Update a vendor's contact, GSTIN, or active status."""
    vendor = db.get(Vendor, vendor_id)
    if vendor is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vendor not found")

    if "code" in payload.model_fields_set and payload.code and payload.code != vendor.code:
        dup = db.execute(
            select(Vendor).where(Vendor.code == payload.code, Vendor.id != vendor_id)
        ).scalar_one_or_none()
        if dup is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Vendor with code '{payload.code}' already exists",
            )
        vendor.code = payload.code

    for field in ("name", "contact_person", "phone", "email", "gstin", "address", "is_active"):
        if field in payload.model_fields_set:
            val = getattr(payload, field)
            if field in ("name", "is_active") and val is None:
                continue
            setattr(vendor, field, val)

    db.commit()
    db.refresh(vendor)
    return VendorResponse.model_validate(vendor)


def delete_vendor(db: Session, vendor_id: int) -> None:
    """Delete a vendor record only if it has no linked POs or GRNs."""
    vendor = db.get(Vendor, vendor_id)
    if vendor is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vendor not found")
    in_po = (
        db.execute(
            select(PurchaseOrder.id).where(PurchaseOrder.vendor_id == vendor_id).limit(1)
        ).scalar_one_or_none()
        is not None
    )
    in_grn = (
        db.execute(
            select(GoodsReceipt.id).where(GoodsReceipt.vendor_id == vendor_id).limit(1)
        ).scalar_one_or_none()
        is not None
    )
    if in_po or in_grn:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot delete vendor with existing Purchase Orders or Goods Receipts; deactivate it instead",
        )
    db.delete(vendor)
    db.commit()
