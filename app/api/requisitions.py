from fastapi import APIRouter, Depends, File, Query, Response, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_roles
from app.core.database import get_db
from app.models.requisition import RequisitionStatus
from app.models.user import User, UserRole
from app.schemas.requisition import (
    PRCreateRequest,
    PRRejectRequest,
    PRResponse,
    PRUpdateRequest,
)
from app.schemas.stock import ExcelImportSummary
from app.services.requisition_service import (
    approve_pr,
    build_pr_template_xlsx,
    create_pr,
    create_pr_from_low_stock,
    delete_pr,
    export_pr_xlsx,
    get_pr_or_404,
    list_prs,
    process_pr_import,
    reject_pr,
    to_pr_response,
    update_pr,
)

router = APIRouter(prefix="/api/requisitions", tags=["Purchase Requisitions (PR)"])

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get("/template")
def download_pr_template(
    from_low_stock: bool = Query(default=False),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> StreamingResponse:
    """Download a blank or low-stock pre-filled PR .xlsx template (Admin & Pharmacist)."""
    stream = build_pr_template_xlsx(db=db, from_low_stock=from_low_stock)
    filename = "low_stock_requisition.xlsx" if from_low_stock else "purchase_requisition_template.xlsx"
    return StreamingResponse(
        stream,
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/import", response_model=ExcelImportSummary)
def import_pr_excel(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ExcelImportSummary:
    """Upload a PR .xlsx sheet to create a pending requisition (Admin & Pharmacist)."""
    return process_pr_import(db=db, upload=file, current_user=current_user)


@router.get("", response_model=list[PRResponse])
def get_requisitions(
    status_filter: RequisitionStatus | None = Query(default=None, alias="status"),
    q: str | None = Query(default=None),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> list[PRResponse]:
    """List Purchase Requisitions newest-first (Admin & Pharmacist)."""
    return list_prs(db=db, status_filter=status_filter, q=q)


@router.post("", response_model=PRResponse, status_code=status.HTTP_201_CREATED)
def add_requisition(
    payload: PRCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PRResponse:
    """Create a new Purchase Requisition (Admin & Pharmacist)."""
    return create_pr(db=db, payload=payload, current_user=current_user)


@router.post("/from-low-stock", response_model=PRResponse, status_code=status.HTTP_201_CREATED)
def generate_low_stock_requisition(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PRResponse:
    """Generate a pending PR from all items at or below reorder_level (Admin & Pharmacist)."""
    return create_pr_from_low_stock(db=db, current_user=current_user)


@router.get("/{pr_id}", response_model=PRResponse)
def get_requisition(
    pr_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> PRResponse:
    """Get full line details of a Purchase Requisition (Admin & Pharmacist)."""
    return to_pr_response(get_pr_or_404(db, pr_id))


@router.get("/{pr_id}/export")
def download_pr_excel(
    pr_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> StreamingResponse:
    """Export a Purchase Requisition as an .xlsx workbook (Admin & Pharmacist)."""
    filename, stream = export_pr_xlsx(db=db, pr_id=pr_id)
    return StreamingResponse(
        stream,
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.patch("/{pr_id}", response_model=PRResponse)
def edit_requisition(
    pr_id: int,
    payload: PRUpdateRequest,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> PRResponse:
    """Edit a pending Purchase Requisition (Admin & Pharmacist)."""
    return update_pr(db=db, pr_id=pr_id, payload=payload)


@router.delete("/{pr_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_requisition(
    pr_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> Response:
    """Delete a pending or rejected Purchase Requisition (Admin & Pharmacist)."""
    delete_pr(db=db, pr_id=pr_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{pr_id}/approve", response_model=PRResponse)
def approve_requisition(
    pr_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
) -> PRResponse:
    """Approve a pending Purchase Requisition (Admin only)."""
    return approve_pr(db=db, pr_id=pr_id, current_user=current_user)


@router.post("/{pr_id}/reject", response_model=PRResponse)
def reject_requisition(
    pr_id: int,
    payload: PRRejectRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
) -> PRResponse:
    """Reject a pending Purchase Requisition with a reason (Admin only)."""
    return reject_pr(db=db, pr_id=pr_id, payload=payload, current_user=current_user)
