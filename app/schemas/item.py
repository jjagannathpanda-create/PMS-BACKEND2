from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _strip_required(value: object) -> str:
    if value is None:
        raise ValueError("Value is required")
    text = str(value).strip()
    if not text:
        raise ValueError("Value cannot be blank")
    return text


def _strip_optional(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


class _ItemBaseFields(BaseModel):
    """Shared Item Master field definitions and text normalization."""

    sku: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=200)
    generic_name: str | None = Field(default=None, max_length=200)
    category: str | None = Field(default=None, max_length=100)
    manufacturer: str | None = Field(default=None, max_length=150)
    unit: str = Field(default="Strip", min_length=1, max_length=40)
    mrp: Decimal = Field(..., gt=0)
    sale_price: Decimal = Field(..., gt=0)
    tax_percent: Decimal = Field(default=Decimal("0.00"), ge=0, le=100)
    reorder_level: int = Field(default=10, ge=0)

    @field_validator("sku", "name", "unit", mode="before")
    @classmethod
    def validate_required_text(cls, value: object) -> str:
        return _strip_required(value)

    @field_validator("generic_name", "category", "manufacturer", mode="before")
    @classmethod
    def validate_optional_text(cls, value: object) -> str | None:
        return _strip_optional(value)


class ItemImportRow(_ItemBaseFields):
    """Validated row from an Item Master Excel upload."""


class ItemCreateRequest(_ItemBaseFields):
    """Admin request to manually create a single Item Master medicine."""


class ItemUpdateRequest(BaseModel):
    """Admin request to partially update an Item Master medicine."""

    sku: str | None = Field(default=None, min_length=1, max_length=64)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    generic_name: str | None = Field(default=None, max_length=200)
    category: str | None = Field(default=None, max_length=100)
    manufacturer: str | None = Field(default=None, max_length=150)
    unit: str | None = Field(default=None, min_length=1, max_length=40)
    mrp: Decimal | None = Field(default=None, gt=0)
    sale_price: Decimal | None = Field(default=None, gt=0)
    tax_percent: Decimal | None = Field(default=None, ge=0, le=100)
    reorder_level: int | None = Field(default=None, ge=0)

    @field_validator("sku", "name", "unit", mode="before")
    @classmethod
    def validate_optional_non_blank(cls, value: object) -> str | None:
        if value is None:
            return None
        return _strip_required(value)

    @field_validator("generic_name", "category", "manufacturer", mode="before")
    @classmethod
    def validate_nullable_text(cls, value: object) -> str | None:
        return _strip_optional(value)


class StockBatchResponse(BaseModel):
    """Batch inventory record belonging to an Item and Store."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    store_id: int
    store_code: str | None = None
    store_name: str | None = None
    item_id: int
    batch_number: str
    expiry_date: date
    quantity: int
    purchase_price: Decimal
    updated_at: datetime


class ItemSummaryResponse(BaseModel):
    """Item Master record enriched with live non-expired stock total."""

    id: int
    sku: str
    name: str
    generic_name: str | None
    category: str | None
    manufacturer: str | None
    unit: str
    mrp: Decimal
    sale_price: Decimal
    tax_percent: Decimal
    reorder_level: int
    total_stock: int
    earliest_expiry: date | None
    is_low_stock: bool
    created_at: datetime
    updated_at: datetime


class ItemDetailResponse(ItemSummaryResponse):
    """Item Master details plus all individual stock batches."""

    batches: list[StockBatchResponse]
