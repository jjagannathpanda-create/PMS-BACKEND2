from datetime import date
from io import BytesIO
from uuid import uuid4

from fastapi import HTTPException, UploadFile, status
from openpyxl import Workbook
from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.models.import_log import ImportType
from app.models.item import Item, StockBatch
from app.models.requisition import (
    PurchaseRequisition,
    PurchaseRequisitionItem,
    RequisitionStatus,
)
from app.models.user import User
from app.schemas.requisition import (
    PRCreateRequest,
    PRImportRow,
    PRItemResponse,
    PRLineInput,
    PRRejectRequest,
    PRResponse,
    PRUpdateRequest,
)
from app.schemas.stock import ExcelImportSummary, ImportRowError
from app.services.excel_service import (
    _format_pydantic_error,
    _read_excel_rows,
    _save_import_log,
    _style_header_and_widths,
    build_xlsx_template,
    sanitize_excel_cell,
)

PR_HEADERS = ["sku", "requested_qty", "notes"]
PR_SAMPLE = ["MED-1001", 100, "Reorder below safety stock"]


def _next_pr_number() -> str:
    return f"PR-{date.today().strftime('%Y%m%d')}-{uuid4().hex[:6].upper()}"


def _fetch_items_map(db: Session, item_ids: list[int]) -> dict[int, Item]:
    items = db.execute(select(Item).where(Item.id.in_(item_ids))).scalars().all()
    items_map = {item.id: item for item in items}
    missing = [item_id for item_id in item_ids if item_id not in items_map]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Medicine(s) not found: {', '.join(str(i) for i in missing)}",
        )
    return items_map


def get_pr_or_404(db: Session, pr_id: int) -> PurchaseRequisition:
    """Load a Purchase Requisition with requester, approver, and item details or raise 404."""
    stmt = (
        select(PurchaseRequisition)
        .options(
            joinedload(PurchaseRequisition.requester),
            joinedload(PurchaseRequisition.approver),
            selectinload(PurchaseRequisition.items).joinedload(PurchaseRequisitionItem.item),
        )
        .where(PurchaseRequisition.id == pr_id)
    )
    pr = db.execute(stmt).scalar_one_or_none()
    if pr is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Purchase Requisition not found")
    return pr


def to_pr_response(pr: PurchaseRequisition) -> PRResponse:
    return PRResponse(
        id=pr.id,
        pr_number=pr.pr_number,
        requested_by=pr.requested_by,
        requested_by_name=pr.requester.name,
        approved_by=pr.approved_by,
        approved_by_name=pr.approver.name if pr.approver else None,
        status=pr.status,
        needed_by=pr.needed_by,
        notes=pr.notes,
        rejection_reason=pr.rejection_reason,
        created_at=pr.created_at,
        updated_at=pr.updated_at,
        items=[
            PRItemResponse(
                id=line.id,
                item_id=line.item_id,
                sku=line.item.sku,
                item_name=line.item.name,
                unit=line.item.unit,
                requested_qty=line.requested_qty,
                notes=line.notes,
            )
            for line in pr.items
        ],
    )


def list_prs(
    db: Session,
    status_filter: RequisitionStatus | None = None,
    q: str | None = None,
) -> list[PRResponse]:
    stmt = (
        select(PurchaseRequisition)
        .options(
            joinedload(PurchaseRequisition.requester),
            joinedload(PurchaseRequisition.approver),
            selectinload(PurchaseRequisition.items).joinedload(PurchaseRequisitionItem.item),
        )
        .order_by(PurchaseRequisition.created_at.desc(), PurchaseRequisition.id.desc())
    )
    if status_filter is not None:
        stmt = stmt.where(PurchaseRequisition.status == status_filter)
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                PurchaseRequisition.pr_number.ilike(pattern),
                PurchaseRequisition.notes.ilike(pattern),
            )
        )
    prs = db.execute(stmt).scalars().all()
    return [to_pr_response(pr) for pr in prs]


def create_pr(db: Session, payload: PRCreateRequest, current_user: User) -> PRResponse:
    _fetch_items_map(db, [line.item_id for line in payload.items])
    pr = PurchaseRequisition(
        pr_number=_next_pr_number(),
        requested_by=current_user.id,
        status=RequisitionStatus.PENDING,
        needed_by=payload.needed_by,
        notes=payload.notes,
        items=[
            PurchaseRequisitionItem(
                item_id=line.item_id,
                requested_qty=line.requested_qty,
                notes=line.notes,
            )
            for line in payload.items
        ],
    )
    db.add(pr)
    db.commit()
    return to_pr_response(get_pr_or_404(db, pr.id))


def _query_low_stock_rows(db: Session):
    today = date.today()
    return db.execute(
        select(
            Item.id,
            Item.sku,
            Item.name,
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
        .order_by(Item.name.asc())
    ).all()


def create_pr_from_low_stock(db: Session, current_user: User) -> PRResponse:
    low_rows = _query_low_stock_rows(db)
    if not low_rows:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No low-stock medicines found to generate a Purchase Requisition",
        )

    pr = PurchaseRequisition(
        pr_number=_next_pr_number(),
        requested_by=current_user.id,
        status=RequisitionStatus.PENDING,
        notes="Auto-generated from low-stock alerts",
        items=[
            PurchaseRequisitionItem(
                item_id=row.id,
                requested_qty=max(1, (row.reorder_level * 2 or 10) - int(row.total_stock or 0)),
                notes=f"Current stock: {int(row.total_stock or 0)}, reorder level: {row.reorder_level}",
            )
            for row in low_rows
        ],
    )
    db.add(pr)
    db.commit()
    return to_pr_response(get_pr_or_404(db, pr.id))


def update_pr(db: Session, pr_id: int, payload: PRUpdateRequest) -> PRResponse:
    pr = get_pr_or_404(db, pr_id)
    if pr.status != RequisitionStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only pending Purchase Requisitions can be edited",
        )

    if "needed_by" in payload.model_fields_set:
        pr.needed_by = payload.needed_by
    if "notes" in payload.model_fields_set:
        pr.notes = payload.notes
    if payload.items is not None:
        _fetch_items_map(db, [line.item_id for line in payload.items])
        pr.items.clear()
        db.flush()
        for line in payload.items:
            pr.items.append(
                PurchaseRequisitionItem(
                    item_id=line.item_id,
                    requested_qty=line.requested_qty,
                    notes=line.notes,
                )
            )

    db.commit()
    return to_pr_response(get_pr_or_404(db, pr.id))


def delete_pr(db: Session, pr_id: int) -> None:
    pr = get_pr_or_404(db, pr_id)
    if pr.status not in (RequisitionStatus.PENDING, RequisitionStatus.REJECTED):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Approved or converted Purchase Requisitions cannot be deleted",
        )
    db.delete(pr)
    db.commit()


def approve_pr(db: Session, pr_id: int, current_user: User) -> PRResponse:
    pr = get_pr_or_404(db, pr_id)
    if pr.status != RequisitionStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only pending Purchase Requisitions can be approved",
        )
    pr.status = RequisitionStatus.APPROVED
    pr.approved_by = current_user.id
    pr.rejection_reason = None
    db.commit()
    return to_pr_response(get_pr_or_404(db, pr.id))


def reject_pr(db: Session, pr_id: int, payload: PRRejectRequest, current_user: User) -> PRResponse:
    pr = get_pr_or_404(db, pr_id)
    if pr.status != RequisitionStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only pending Purchase Requisitions can be rejected",
        )
    pr.status = RequisitionStatus.REJECTED
    pr.approved_by = current_user.id
    pr.rejection_reason = payload.reason
    db.commit()
    return to_pr_response(get_pr_or_404(db, pr.id))


def build_pr_template_xlsx(db: Session, from_low_stock: bool = False) -> BytesIO:
    """Build a blank or low-stock pre-filled Purchase Requisition .xlsx template."""
    if not from_low_stock:
        return build_xlsx_template("PurchaseRequisition", PR_HEADERS, PR_SAMPLE)

    low_rows = _query_low_stock_rows(db)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "PurchaseRequisition"
    sheet.append(PR_HEADERS)
    if not low_rows:
        sheet.append(PR_SAMPLE)
    else:
        for row in low_rows:
            suggested = max(1, (row.reorder_level * 2 or 10) - int(row.total_stock or 0))
            sheet.append(
                [
                    sanitize_excel_cell(row.sku),
                    suggested,
                    sanitize_excel_cell(
                        f"{row.name} (stock {int(row.total_stock or 0)} <= reorder {row.reorder_level})"
                    ),
                ]
            )
    _style_header_and_widths(sheet, len(PR_HEADERS))
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return output


def export_pr_xlsx(db: Session, pr_id: int) -> tuple[str, BytesIO]:
    """Export a Purchase Requisition as a formula-safe .xlsx sheet."""
    pr = get_pr_or_404(db, pr_id)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "PurchaseRequisition"
    headers = ["pr_number", "status", "sku", "medicine", "unit", "requested_qty", "notes"]
    sheet.append(headers)
    for line in pr.items:
        sheet.append(
            [
                sanitize_excel_cell(pr.pr_number),
                pr.status.value,
                sanitize_excel_cell(line.item.sku),
                sanitize_excel_cell(line.item.name),
                sanitize_excel_cell(line.item.unit),
                line.requested_qty,
                sanitize_excel_cell(line.notes or ""),
            ]
        )
    _style_header_and_widths(sheet, len(headers))
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return f"{pr.pr_number}.xlsx", output


def process_pr_import(db: Session, upload: UploadFile, current_user: User) -> ExcelImportSummary:
    """Validate a PR .xlsx upload and create a pending Purchase Requisition."""
    filename, rows = _read_excel_rows(upload, required_headers=["sku", "requested_qty"])
    errors: list[ImportRowError] = []
    valid_lines: list[PRLineInput] = []
    seen_skus: set[str] = set()

    for row_num, raw_row in rows:
        raw_sku = str(raw_row.get("sku")).strip() if raw_row.get("sku") is not None else None
        try:
            parsed = PRImportRow.model_validate(raw_row)
        except ValidationError as exc:
            errors.append(ImportRowError(row=row_num, sku=raw_sku, error=_format_pydantic_error(exc)))
            continue

        if parsed.sku in seen_skus:
            errors.append(ImportRowError(row=row_num, sku=parsed.sku, error="Duplicate SKU in PR upload"))
            continue

        item = db.execute(select(Item).where(Item.sku == parsed.sku)).scalar_one_or_none()
        if item is None:
            errors.append(ImportRowError(row=row_num, sku=parsed.sku, error=f"SKU '{parsed.sku}' not found"))
            continue

        seen_skus.add(parsed.sku)
        valid_lines.append(PRLineInput(item_id=item.id, requested_qty=parsed.requested_qty, notes=parsed.notes))

    inserted = 0
    if valid_lines:
        create_pr(
            db,
            PRCreateRequest(notes=f"Imported from {filename}", items=valid_lines),
            current_user,
        )
        inserted = len(valid_lines)

    return _save_import_log(
        db=db,
        user=current_user,
        import_type=ImportType.PURCHASE_REQUISITION,
        filename=filename,
        total_rows=len(rows),
        inserted=inserted,
        updated=0,
        errors=errors,
    )
