from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.store import StoreType
from app.schemas._validators import clean_optional_text, clean_required_text


class StoreResponse(BaseModel):
    """Store summary with live non-expired inventory totals."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    store_type: StoreType
    is_sellable: bool
    is_active: bool
    address: str | None
    total_units: int = 0
    sku_count: int = 0
    batch_count: int = 0
    created_at: datetime
    updated_at: datetime


class WarehouseStockAddRequest(BaseModel):
    """Admin request to add or top-up a medicine batch directly inside Warehouse."""

    item_id: int = Field(..., gt=0)
    batch_number: str = Field(..., min_length=1, max_length=80)
    expiry_date: date
    quantity: int = Field(..., gt=0)
    purchase_price: Decimal = Field(default=Decimal("0.00"), ge=0)
    notes: str | None = Field(default=None, max_length=255)

    @field_validator("batch_number", mode="before")
    @classmethod
    def validate_batch(cls, value: object) -> str:
        return clean_required_text(value, "Batch number")

    @field_validator("notes", mode="before")
    @classmethod
    def validate_notes(cls, value: object) -> str | None:
        return clean_optional_text(value)

    @field_validator("expiry_date")
    @classmethod
    def reject_expired(cls, value: date) -> date:
        if value <= date.today():
            raise ValueError("Batch expiry date must be in the future")
        return value


class WarehouseBatchResponse(BaseModel):
    """Batch inventory record enriched with store and medicine details."""

    id: int
    store_id: int
    store_code: str
    store_name: str
    item_id: int
    sku: str
    item_name: str
    generic_name: str | None
    unit: str
    batch_number: str
    expiry_date: date
    quantity: int
    purchase_price: Decimal
    updated_at: datetime
