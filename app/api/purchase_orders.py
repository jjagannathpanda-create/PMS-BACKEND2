from fastapi import APIRouter, Depends, File, Query, Response, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_roles
from app.core.database import get_db
from app.models.purchase_order import PurchaseOrderStatus
from app.models.user import User, UserRole
from app.schemas.purchase_order import (
    POCreateRequest,
    POResponse,
    POUpdateRequest,
    VendorLastPriceInfo,
)
from app.schemas.stock import ExcelImportSummary
from app.services.purchase_order_service import (
    build_po_pdf,
    build_po_template_xlsx,
    close_po_short,
    create_po,
    delete_po,
    export_po_xlsx,
    get_po_or_404,
    get_vendor_last_prices,
    list_pos,
    mark_po_sent,
    process_po_import,
    to_po_response,
    update_po,
)

router = APIRouter(prefix="/api/purchase-orders", tags=["Purchase Orders (PO)"])

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get("/template")
def download_po_template(
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> StreamingResponse:
    """Download a formatted .xlsx template for Purchase Orders (Admin only)."""
    stream = build_po_template_xlsx()
    return StreamingResponse(
        stream,
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": 'attachment; filename="purchase_order_template.xlsx"'},
    )


@router.post("/import", response_model=ExcelImportSummary)
def import_po_excel(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
) -> ExcelImportSummary:
    """Bulk import draft Purchase Orders from an .xlsx sheet (Admin only)."""
    return process_po_import(db=db, upload=file, current_user=current_user)


@router.get("", response_model=list[POResponse])
def get_purchase_orders(
    status_filter: PurchaseOrderStatus | None = Query(default=None, alias="status"),
    q: str | None = Query(default=None),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> list[POResponse]:
    """List Purchase Orders newest-first (Admin & Pharmacist)."""
    return list_pos(db=db, status_filter=status_filter, q=q)


@router.post("", response_model=POResponse, status_code=status.HTTP_201_CREATED)
def add_purchase_order(
    payload: POCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
) -> POResponse:
    """Create a Purchase Order manually or from an approved PR (Admin only)."""
    return create_po(db=db, payload=payload, current_user=current_user)


@router.get("/last-prices", response_model=dict[int, VendorLastPriceInfo])
def get_last_vendor_prices(
    vendor_id: int = Query(..., gt=0),
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict[int, VendorLastPriceInfo]:
    """Return the most recent GRN/PO unit price per medicine for a vendor (Admin only)."""
    return get_vendor_last_prices(db=db, vendor_id=vendor_id)


@router.get("/{po_id}", response_model=POResponse)
def get_purchase_order(
    po_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> POResponse:
    """Get full details of a Purchase Order (Admin & Pharmacist)."""
    return to_po_response(get_po_or_404(db, po_id))


@router.get("/{po_id}/export")
def download_po_excel(
    po_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> StreamingResponse:
    """Export a vendor-ready .xlsx Purchase Order (Admin & Pharmacist)."""
    filename, stream = export_po_xlsx(db=db, po_id=po_id)
    return StreamingResponse(
        stream,
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/{po_id}/pdf")
def download_po_pdf(
    po_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> StreamingResponse:
    """Generate and stream an A4 Purchase Order PDF to send to a vendor (Admin & Pharmacist)."""
    po = get_po_or_404(db, po_id)
    pdf_stream = build_po_pdf(po)
    return StreamingResponse(
        pdf_stream,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{po.po_number}.pdf"'},
    )


@router.patch("/{po_id}", response_model=POResponse)
def edit_purchase_order(
    po_id: int,
    payload: POUpdateRequest,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> POResponse:
    """Edit a Purchase Order before goods are received (Admin only)."""
    return update_po(db=db, po_id=po_id, payload=payload)


@router.post("/{po_id}/send", response_model=POResponse)
def send_purchase_order_to_vendor(
    po_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> POResponse:
    """Mark a draft Purchase Order as Sent to Vendor (Admin only)."""
    return mark_po_sent(db=db, po_id=po_id)


@router.post("/{po_id}/close-short", response_model=POResponse)
def close_purchase_order_short(
    po_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> POResponse:
    """Close a partially received Purchase Order when short-supplied (Admin only)."""
    return close_po_short(db=db, po_id=po_id)


@router.delete("/{po_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_purchase_order(
    po_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> Response:
    """Delete a draft or cancelled Purchase Order (Admin only)."""
    delete_po(db=db, po_id=po_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
