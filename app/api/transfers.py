from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_roles
from app.core.database import get_db
from app.models.transfer import TransferStatus
from app.models.user import User, UserRole
from app.schemas.transfer import (
    TransferCancelRequest,
    TransferCreateRequest,
    TransferDispatchRequest,
    TransferReceiveRequest,
    TransferResponse,
)
from app.services.transfer_service import (
    build_transfer_pdf,
    cancel_transfer,
    create_transfer,
    dispatch_transfer,
    get_transfer_or_404,
    list_transfers,
    receive_transfer,
    to_transfer_response,
)

router = APIRouter(prefix="/api/transfers", tags=["Store Transfers"])


@router.get("", response_model=list[TransferResponse])
def get_transfers(
    status_filter: TransferStatus | None = Query(default=None, alias="status"),
    q: str | None = Query(default=None, description="Search transfer #, medicine, or notes"),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> list[TransferResponse]:
    """List Warehouse-to-Pharmacy store transfers."""
    return list_transfers(db, status_filter=status_filter, q=q)


@router.post("", response_model=TransferResponse, status_code=status.HTTP_201_CREATED)
def create_store_transfer(
    payload: TransferCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> TransferResponse:
    """Create a stock request (Requested) or Admin direct send (In Transit)."""
    return create_transfer(db=db, payload=payload, current_user=current_user)


@router.get("/{transfer_id}", response_model=TransferResponse)
def get_transfer_detail(
    transfer_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> TransferResponse:
    """Fetch a single transfer with batch-level details."""
    return to_transfer_response(get_transfer_or_404(db, transfer_id))


@router.post("/{transfer_id}/dispatch", response_model=TransferResponse)
def dispatch_store_transfer(
    transfer_id: int,
    payload: TransferDispatchRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
) -> TransferResponse:
    """Dispatch a Requested transfer from Warehouse into In Transit status (Admin only)."""
    return dispatch_transfer(
        db=db, transfer_id=transfer_id, payload=payload, current_user=current_user
    )


@router.post("/{transfer_id}/receive", response_model=TransferResponse)
def receive_store_transfer(
    transfer_id: int,
    payload: TransferReceiveRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.PHARMACIST)),
) -> TransferResponse:
    """Mark an In Transit shipment as Arrived and add stock to Pharmacy Store (Pharmacist only)."""
    return receive_transfer(
        db=db, transfer_id=transfer_id, payload=payload, current_user=current_user
    )


@router.post("/{transfer_id}/cancel", response_model=TransferResponse)
def cancel_store_transfer(
    transfer_id: int,
    payload: TransferCancelRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> TransferResponse:
    """Cancel a Requested transfer, or recall an In Transit shipment (Admin only for In Transit)."""
    return cancel_transfer(
        db=db, transfer_id=transfer_id, payload=payload, current_user=current_user
    )


@router.get("/{transfer_id}/pdf")
def download_transfer_pdf(
    transfer_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> StreamingResponse:
    """Download a printable A4 Store Transfer Slip PDF."""
    transfer = get_transfer_or_404(db, transfer_id)
    pdf_stream = build_transfer_pdf(transfer)
    return StreamingResponse(
        pdf_stream,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{transfer.transfer_number}.pdf"'
        },
    )
