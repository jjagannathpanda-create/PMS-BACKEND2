from fastapi import APIRouter, Depends, File, Query, Response, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_roles
from app.core.database import get_db
from app.models.user import User, UserRole
from app.schemas.goods_receipt import (
    GRNCreateRequest,
    GRNResponse,
    GRNUpdateRequest,
)
from app.schemas.stock import ExcelImportSummary
from app.services.goods_receipt_service import (
    build_grn_pdf,
    build_grn_template_xlsx,
    create_grn,
    delete_grn,
    export_grn_xlsx,
    get_grn_or_404,
    list_grns,
    process_grn_import,
    to_grn_response,
    update_grn,
)

router = APIRouter(prefix="/api/grn", tags=["Goods Receipts (GRN)"])

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get("/template")
def download_grn_template(
    po_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> StreamingResponse:
    """Download a blank GRN .xlsx template or pre-filled from a PO (Admin & Pharmacist)."""
    stream = build_grn_template_xlsx(db=db, po_id=po_id)
    filename = f"grn_for_po_{po_id}.xlsx" if po_id else "grn_template.xlsx"
    return StreamingResponse(
        stream,
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/import", response_model=ExcelImportSummary)
def import_grn_excel(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ExcelImportSummary:
    """Upload a GRN .xlsx sheet to record physical deliveries into stock (Admin & Pharmacist)."""
    return process_grn_import(db=db, upload=file, current_user=current_user)


@router.get("", response_model=list[GRNResponse])
def get_grns(
    q: str | None = Query(default=None),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> list[GRNResponse]:
    """List Goods Receipts newest-first (Admin & Pharmacist)."""
    return list_grns(db=db, q=q)


@router.post("", response_model=GRNResponse, status_code=status.HTTP_201_CREATED)
def add_grn(
    payload: GRNCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> GRNResponse:
    """Record a Goods Receipt Note against a Sent PO or direct delivery (Admin & Pharmacist)."""
    return create_grn(db=db, payload=payload, current_user=current_user)


@router.get("/{grn_id}", response_model=GRNResponse)
def get_grn(
    grn_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> GRNResponse:
    """Get full details of a Goods Receipt Note (Admin & Pharmacist)."""
    return to_grn_response(get_grn_or_404(db, grn_id))


@router.get("/{grn_id}/export")
def download_grn_excel(
    grn_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> StreamingResponse:
    """Export a GRN discrepancy & batch summary .xlsx workbook (Admin & Pharmacist)."""
    filename, stream = export_grn_xlsx(db=db, grn_id=grn_id)
    return StreamingResponse(
        stream,
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/{grn_id}/pdf")
def download_grn_pdf(
    grn_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> StreamingResponse:
    """Generate and stream an A4 GRN PDF (Admin & Pharmacist)."""
    grn = get_grn_or_404(db, grn_id)
    pdf_stream = build_grn_pdf(grn)
    return StreamingResponse(
        pdf_stream,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{grn.grn_number}.pdf"'},
    )


@router.patch("/{grn_id}", response_model=GRNResponse)
def edit_grn(
    grn_id: int,
    payload: GRNUpdateRequest,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> GRNResponse:
    """Update GRN header metadata such as challan number or notes (Admin only)."""
    return update_grn(db=db, grn_id=grn_id, payload=payload)


@router.delete("/{grn_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_grn(
    grn_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
) -> Response:
    """Reverse and delete a GRN only if received stock is still unconsumed (Admin only)."""
    delete_grn(db=db, grn_id=grn_id, current_user=current_user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
