from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from typing import Any

from fastapi import HTTPException, UploadFile, status
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.worksheet import Worksheet
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.config import settings
from app.models.import_log import ImportLog, ImportType
from app.models.invoice import Invoice, InvoiceItem
from app.models.item import Item, StockBatch
from app.models.stock_event import StockEventType
from app.models.user import User
from app.schemas.item import ItemImportRow
from app.schemas.stock import ExcelImportSummary, ImportRowError, StockImportRow
from app.services.billing_utils import local_date_range
from app.services.stock_event_service import record_stock_event
from app.services.store_service import WAREHOUSE_STORE_CODE, get_store_by_code

FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

ITEM_MASTER_HEADERS = [
    "sku",
    "name",
    "generic_name",
    "category",
    "manufacturer",
    "unit",
    "mrp",
    "sale_price",
    "tax_percent",
    "reorder_level",
]

ITEM_MASTER_SAMPLE = [
    "MED-1001",
    "Paracetamol 650mg",
    "Paracetamol",
    "Tablet",
    "Micro Labs",
    "Strip",
    35.00,
    32.00,
    12.00,
    50,
]

STOCK_UPDATE_HEADERS = [
    "sku",
    "batch_number",
    "expiry_date",
    "quantity_delta",
    "purchase_price",
    "store_code",
]

STOCK_UPDATE_SAMPLE = [
    "MED-1001",
    "B-2026-01",
    "2028-06-30",
    100,
    24.50,
    "WAREHOUSE",
]


def _style_header_and_widths(sheet: Worksheet, header_count: int) -> None:
    """Apply consistent emerald header styling and auto-fit column widths."""
    header_fill = PatternFill(start_color="059669", end_color="059669", fill_type="solid")
    header_font = Font(bold=True, color="FFFFFF")

    for col_idx in range(1, header_count + 1):
        cell = sheet.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font

    for column_cells in sheet.columns:
        max_len = max(len(str(cell.value or "")) for cell in column_cells)
        col_letter = column_cells[0].column_letter
        sheet.column_dimensions[col_letter].width = max(max_len + 4, 14)


def sanitize_excel_cell(value: Any) -> Any:
    """Neutralize spreadsheet formula injection in exported string cells."""
    if isinstance(value, str) and value.startswith(FORMULA_PREFIXES):
        return f"'{value}"
    return value


def build_xlsx_template(sheet_title: str, headers: list[str], sample_row: list[Any]) -> BytesIO:
    """Create a formatted .xlsx template with column headers and one sample row."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = sheet_title

    sheet.append(headers)
    sheet.append(sample_row)
    _style_header_and_widths(sheet, len(headers))

    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return output


def build_daily_sales_report(db: Session, start_date: date, end_date: date) -> BytesIO:
    """Export invoices and batch line items within [start_date, end_date] as a safe .xlsx report."""
    start_dt, end_exclusive_dt = local_date_range(start_date, end_date)
    invoices = (
        db.execute(
            select(Invoice)
            .options(
                joinedload(Invoice.pharmacist),
                selectinload(Invoice.items).joinedload(InvoiceItem.item),
                selectinload(Invoice.items).joinedload(InvoiceItem.batch),
            )
            .where(Invoice.created_at >= start_dt, Invoice.created_at < end_exclusive_dt)
            .order_by(Invoice.created_at.asc(), Invoice.id.asc())
        )
        .scalars()
        .all()
    )

    workbook = Workbook()
    sales_sheet = workbook.active
    sales_sheet.title = "DailySales"
    sales_headers = [
        "Invoice Number",
        "Created At",
        "Customer Name",
        "Customer Phone",
        "Pharmacist",
        "Payment Method",
        "Subtotal",
        "Tax Total",
        "Discount",
        "Grand Total",
    ]
    sales_sheet.append(sales_headers)

    total_subtotal = Decimal("0.00")
    total_tax = Decimal("0.00")
    total_discount = Decimal("0.00")
    total_grand = Decimal("0.00")

    for inv in invoices:
        total_subtotal += inv.subtotal
        total_tax += inv.tax_total
        total_discount += inv.discount
        total_grand += inv.grand_total
        sales_sheet.append(
            [
                sanitize_excel_cell(inv.invoice_number),
                inv.created_at.strftime("%Y-%m-%d %H:%M:%S"),
                sanitize_excel_cell(inv.customer_name),
                sanitize_excel_cell(inv.customer_phone or ""),
                sanitize_excel_cell(inv.pharmacist.name),
                sanitize_excel_cell(inv.payment_method.value.upper()),
                float(inv.subtotal),
                float(inv.tax_total),
                float(inv.discount),
                float(inv.grand_total),
            ]
        )

    sales_sheet.append(
        [
            "TOTAL",
            f"{len(invoices)} invoice(s)",
            "",
            "",
            "",
            "",
            float(total_subtotal),
            float(total_tax),
            float(total_discount),
            float(total_grand),
        ]
    )
    _style_header_and_widths(sales_sheet, len(sales_headers))

    lines_sheet = workbook.create_sheet(title="LineItems")
    line_headers = [
        "Invoice Number",
        "SKU",
        "Medicine Name",
        "Batch Number",
        "Expiry Date",
        "Quantity",
        "Unit Price",
        "Tax Amount",
        "Line Total",
    ]
    lines_sheet.append(line_headers)
    for inv in invoices:
        for line in inv.items:
            lines_sheet.append(
                [
                    sanitize_excel_cell(inv.invoice_number),
                    sanitize_excel_cell(line.item.sku),
                    sanitize_excel_cell(line.item.name),
                    sanitize_excel_cell(line.batch.batch_number),
                    line.batch.expiry_date.isoformat(),
                    line.quantity,
                    float(line.unit_price),
                    float(line.tax_amount),
                    float(line.line_total),
                ]
            )
    _style_header_and_widths(lines_sheet, len(line_headers))

    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return output


def _format_pydantic_error(exc: ValidationError) -> str:
    """Convert Pydantic ValidationError into a concise single-line message."""
    messages = []
    for err in exc.errors():
        field = ".".join(str(part) for part in err.get("loc", []))
        msg = err.get("msg", "Invalid value")
        messages.append(f"{field}: {msg}" if field else msg)
    return "; ".join(messages)


def _normalize_excel_date(value: Any) -> Any:
    """Convert Excel datetime cells or ISO strings to date where applicable."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, str):
        return value.strip()
    return value


def _read_excel_rows(
    upload: UploadFile,
    required_headers: list[str],
) -> tuple[str, list[tuple[int, dict[str, Any]]]]:
    """Validate an uploaded .xlsx file and extract non-empty rows mapped by header."""
    filename = (upload.filename or "upload.xlsx").strip()
    if not filename.lower().endswith(".xlsx"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only .xlsx Excel files are supported (macros like .xlsm are rejected)",
        )

    raw_bytes = upload.file.read()
    max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    if not raw_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded Excel file is empty",
        )
    if len(raw_bytes) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File exceeds maximum allowed size of {settings.MAX_UPLOAD_SIZE_MB} MB",
        )
    if not raw_bytes.startswith(b"PK\x03\x04"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid .xlsx file format",
        )

    workbook = load_workbook(BytesIO(raw_bytes), data_only=True, read_only=True)
    try:
        sheet = workbook.active
        rows_iter = sheet.iter_rows(values_only=True)
        try:
            raw_headers = next(rows_iter)
        except StopIteration as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Excel sheet contains no header row",
            ) from exc

        headers = [str(col).strip().lower() if col is not None else "" for col in raw_headers]
        missing = [col for col in required_headers if col not in headers]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Missing required column(s): {', '.join(missing)}",
            )

        parsed_rows: list[tuple[int, dict[str, Any]]] = []
        for row_num, values in enumerate(rows_iter, start=2):
            if values is None or all(cell is None or str(cell).strip() == "" for cell in values):
                continue
            row_dict = {
                headers[idx]: values[idx] if idx < len(values) else None
                for idx in range(len(headers))
                if headers[idx]
            }
            parsed_rows.append((row_num, row_dict))

        return filename, parsed_rows
    finally:
        workbook.close()


def _save_import_log(
    db: Session,
    user: User,
    import_type: ImportType,
    filename: str,
    total_rows: int,
    inserted: int,
    updated: int,
    errors: list[ImportRowError],
) -> ExcelImportSummary:
    """Persist an import audit record and return the standardized summary."""
    log = ImportLog(
        uploaded_by=user.id,
        import_type=import_type,
        filename=filename,
        total_rows=total_rows,
        success_rows=inserted + updated,
        failed_rows=len(errors),
        errors_json=[err.model_dump() for err in errors],
    )
    db.add(log)
    db.commit()
    db.refresh(log)

    return ExcelImportSummary(
        import_log_id=log.id,
        filename=filename,
        import_type=import_type,
        total_rows=total_rows,
        inserted=inserted,
        updated=updated,
        failed_rows=len(errors),
        errors=errors,
    )


def process_item_master_import(db: Session, upload: UploadFile, current_user: User) -> ExcelImportSummary:
    """Validate and upsert Item Master products from an .xlsx upload."""
    filename, rows = _read_excel_rows(upload, required_headers=["sku", "name", "mrp", "sale_price"])

    inserted = 0
    updated = 0
    errors: list[ImportRowError] = []

    for row_num, raw_row in rows:
        raw_sku = str(raw_row.get("sku")).strip() if raw_row.get("sku") is not None else None
        try:
            row = ItemImportRow.model_validate(raw_row)
        except ValidationError as exc:
            errors.append(ImportRowError(row=row_num, sku=raw_sku, error=_format_pydantic_error(exc)))
            continue

        existing = db.execute(select(Item).where(Item.sku == row.sku)).scalar_one_or_none()
        if existing is None:
            item = Item(
                sku=row.sku,
                name=row.name,
                generic_name=row.generic_name,
                category=row.category,
                manufacturer=row.manufacturer,
                unit=row.unit,
                mrp=row.mrp,
                sale_price=row.sale_price,
                tax_percent=row.tax_percent,
                reorder_level=row.reorder_level,
            )
            db.add(item)
            db.flush()
            inserted += 1
        else:
            existing.name = row.name
            existing.generic_name = row.generic_name
            existing.category = row.category
            existing.manufacturer = row.manufacturer
            existing.unit = row.unit
            existing.mrp = row.mrp
            existing.sale_price = row.sale_price
            existing.tax_percent = row.tax_percent
            existing.reorder_level = row.reorder_level
            updated += 1

    return _save_import_log(
        db=db,
        user=current_user,
        import_type=ImportType.ITEM_MASTER,
        filename=filename,
        total_rows=len(rows),
        inserted=inserted,
        updated=updated,
        errors=errors,
    )


def process_stock_import(db: Session, upload: UploadFile, current_user: User) -> ExcelImportSummary:
    """Validate and apply batch-wise stock updates from an .xlsx upload."""
    filename, rows = _read_excel_rows(
        upload,
        required_headers=["sku", "batch_number", "expiry_date", "quantity_delta"],
    )

    default_store = get_store_by_code(db, WAREHOUSE_STORE_CODE)

    inserted = 0
    updated = 0
    errors: list[ImportRowError] = []

    for row_num, raw_row in rows:
        raw_sku = str(raw_row.get("sku")).strip() if raw_row.get("sku") is not None else None
        normalized_row = dict(raw_row)
        normalized_row["expiry_date"] = _normalize_excel_date(raw_row.get("expiry_date"))

        try:
            row = StockImportRow.model_validate(normalized_row)
        except ValidationError as exc:
            errors.append(ImportRowError(row=row_num, sku=raw_sku, error=_format_pydantic_error(exc)))
            continue

        target_store = default_store
        if row.store_code:
            try:
                target_store = get_store_by_code(db, row.store_code)
            except HTTPException:
                errors.append(
                    ImportRowError(
                        row=row_num,
                        sku=row.sku,
                        error=f"Store code '{row.store_code}' not found (use WAREHOUSE or PHARMACY)",
                    )
                )
                continue

        item = db.execute(select(Item).where(Item.sku == row.sku)).scalar_one_or_none()
        if item is None:
            errors.append(
                ImportRowError(
                    row=row_num,
                    sku=row.sku,
                    error=f"SKU '{row.sku}' does not exist in Item Master",
                )
            )
            continue

        batch = db.execute(
            select(StockBatch).where(
                StockBatch.store_id == target_store.id,
                StockBatch.item_id == item.id,
                StockBatch.batch_number == row.batch_number,
            )
        ).scalar_one_or_none()

        if batch is None:
            if row.quantity_delta <= 0:
                errors.append(
                    ImportRowError(
                        row=row_num,
                        sku=row.sku,
                        error=f"New batch '{row.batch_number}' must have positive quantity_delta",
                    )
                )
                continue

            new_batch = StockBatch(
                store_id=target_store.id,
                item_id=item.id,
                batch_number=row.batch_number,
                expiry_date=row.expiry_date,
                quantity=row.quantity_delta,
                purchase_price=row.purchase_price,
            )
            db.add(new_batch)
            db.flush()
            record_stock_event(
                db,
                store_id=target_store.id,
                item_id=item.id,
                batch_id=new_batch.id,
                performed_by=current_user.id,
                event_type=StockEventType.STOCK_IN,
                quantity_delta=row.quantity_delta,
                quantity_before=0,
                quantity_after=row.quantity_delta,
                reference=filename,
                notes=f"Excel stock import ({target_store.name})",
            )
            inserted += 1
        else:
            before_quantity = batch.quantity
            new_quantity = before_quantity + row.quantity_delta
            if new_quantity < 0:
                errors.append(
                    ImportRowError(
                        row=row_num,
                        sku=row.sku,
                        error=(
                            f"Batch '{row.batch_number}' cannot go negative "
                            f"(current={batch.quantity}, delta={row.quantity_delta})"
                        ),
                    )
                )
                continue

            batch.quantity = new_quantity
            batch.expiry_date = row.expiry_date
            if row.purchase_price > 0:
                batch.purchase_price = row.purchase_price
            record_stock_event(
                db,
                store_id=target_store.id,
                item_id=item.id,
                batch_id=batch.id,
                performed_by=current_user.id,
                event_type=(
                    StockEventType.STOCK_IN
                    if row.quantity_delta > 0
                    else StockEventType.ADJUSTMENT
                ),
                quantity_delta=row.quantity_delta,
                quantity_before=before_quantity,
                quantity_after=new_quantity,
                reference=filename,
                notes=f"Excel stock import ({target_store.name})",
            )
            updated += 1

    return _save_import_log(
        db=db,
        user=current_user,
        import_type=ImportType.STOCK_UPDATE,
        filename=filename,
        total_rows=len(rows),
        inserted=inserted,
        updated=updated,
        errors=errors,
    )
