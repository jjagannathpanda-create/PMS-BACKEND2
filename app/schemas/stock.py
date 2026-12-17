from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.import_log import ImportType
from app.models.stock_event import StockEventType


class StockImportRow(BaseModel):
    """Validated row from a Stock Update Excel upload."""

    sku: str = Field(..., min_length=1, max_length=64)
    batch_number: str = Field(..., min_length=1, max_length=80)
    expiry_date: date
    quantity_delta: int = Field(..., ne=0)
    purchase_price: Decimal = Field(default=Decimal("0.00"), ge=0)
    store_code: str | None = Field(default=None, max_length=40)

    @field_validator("sku", "batch_number", mode="before")
    @classmethod
    def strip_required_text(cls, value: object) -> str:
        if value is None:
            raise ValueError("Value is required")
        text = str(value).strip()
        if not text:
            raise ValueError("Value cannot be blank")
        return text

    @field_validator("store_code", mode="before")
    @classmethod
    def normalize_store_code(cls, value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip().upper()
        return text or None

    @field_validator("expiry_date")
    @classmethod
    def reject_expired_date(cls, value: date) -> date:
        if value <= date.today():
            raise ValueError("Batch is already expired or expires today")
        return value


class ImportRowError(BaseModel):
    """Row-level validation error reported back from Excel imports."""

    row: int
    sku: str | None = None
    error: str


class ExcelImportSummary(BaseModel):
    """Summary returned after processing an Item Master or Stock Excel upload."""

    import_log_id: int
    filename: str
    import_type: ImportType
    total_rows: int
    inserted: int
    updated: int
    failed_rows: int
    errors: list[ImportRowError]


class LowStockAlert(BaseModel):
    """Item whose non-expired stock is at or below reorder_level."""

    item_id: int
    sku: str
    name: str
    unit: str
    reorder_level: int
    total_stock: int


class BatchExpiryAlert(BaseModel):
    """Batch that is expired or expiring soon."""

    batch_id: int
    store_id: int | None = None
    store_code: str | None = None
    store_name: str | None = None
    item_id: int
    sku: str
    item_name: str
    batch_number: str
    expiry_date: date
    quantity: int


class StockAlertsResponse(BaseModel):
    """Combined inventory health alerts for Admin and Pharmacist."""

    low_stock_items: list[LowStockAlert]
    expiring_soon_batches: list[BatchExpiryAlert]
    expired_batches: list[BatchExpiryAlert]


class ImportLogResponse(BaseModel):
    """Audit log entry for an Excel import."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    uploaded_by: int
    uploaded_by_name: str
    import_type: ImportType
    filename: str
    total_rows: int
    success_rows: int
    failed_rows: int
    errors_json: list[dict[str, Any]]
    created_at: datetime


class StockAdjustmentRequest(BaseModel):
    """Admin request to manually adjust batch stock or dispose expired stock."""

    batch_id: int = Field(..., gt=0)
    mode: Literal["adjustment", "expired_disposal"]
    quantity_delta: int | None = None
    notes: str = Field(..., min_length=2, max_length=255)

    @field_validator("notes", mode="before")
    @classmethod
    def strip_notes(cls, value: object) -> str:
        if value is None:
            raise ValueError("Reason note is required")
        text = str(value).strip()
        if len(text) < 2:
            raise ValueError("Reason note must be at least 2 characters")
        return text


class StockEventResponse(BaseModel):
    """Single stock movement ledger entry."""

    id: int
    store_id: int | None = None
    store_code: str | None = None
    store_name: str | None = None
    item_id: int
    sku: str
    item_name: str
    unit: str
    batch_id: int
    batch_number: str
    performed_by: int
    performed_by_name: str
    event_type: StockEventType
    quantity_delta: int
    quantity_before: int
    quantity_after: int
    reference: str | None
    notes: str | None
    created_at: datetime
