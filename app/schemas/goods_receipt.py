from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, Field, field_validator

from app.schemas._validators import clean_optional_text, clean_required_text


class GRNLineInput(BaseModel):
    item_id: int = Field(..., gt=0)
    po_item_id: int | None = Field(default=None, gt=0)
    batch_number: str = Field(..., min_length=1, max_length=80)
    expiry_date: date
    received_qty: int = Field(..., gt=0)
    unit_cost: Decimal = Field(default=Decimal("0.00"), ge=0)

    @field_validator("batch_number", mode="before")
    @classmethod
    def validate_batch(cls, value: object) -> str:
        return clean_required_text(value, "Batch number")

    @field_validator("expiry_date")
    @classmethod
    def reject_expired(cls, value: date) -> date:
        if value <= date.today():
            raise ValueError("Batch expiry date must be in the future")
        return value


class GRNCreateRequest(BaseModel):
    vendor_id: int = Field(..., gt=0)
    store_id: int | None = Field(default=None, gt=0)
    purchase_order_id: int | None = Field(default=None, gt=0)
    vendor_challan_no: str = Field(..., min_length=1, max_length=80)
    received_date: date | None = None
    notes: str | None = Field(default=None, max_length=300)
    items: list[GRNLineInput] = Field(..., min_length=1)

    @field_validator("vendor_challan_no", mode="before")
    @classmethod
    def validate_challan(cls, value: object) -> str:
        return clean_required_text(value, "Vendor challan / bill number")

    @field_validator("notes", mode="before")
    @classmethod
    def validate_notes(cls, value: object) -> str | None:
        return clean_optional_text(value)


class GRNUpdateRequest(BaseModel):
    vendor_challan_no: str | None = Field(default=None, min_length=1, max_length=80)
    received_date: date | None = None
    notes: str | None = Field(default=None, max_length=300)

    @field_validator("vendor_challan_no", mode="before")
    @classmethod
    def validate_challan(cls, value: object) -> str | None:
        if value is None:
            return None
        return clean_required_text(value, "Vendor challan / bill number")

    @field_validator("notes", mode="before")
    @classmethod
    def validate_notes(cls, value: object) -> str | None:
        return clean_optional_text(value)


class GRNImportRow(BaseModel):
    vendor_code: str = Field(..., min_length=1, max_length=40)
    vendor_challan_no: str = Field(..., min_length=1, max_length=80)
    po_number: str | None = Field(default=None, max_length=40)
    store_code: str | None = Field(default=None, max_length=40)
    sku: str = Field(..., min_length=1, max_length=64)
    batch_number: str = Field(..., min_length=1, max_length=80)
    expiry_date: date
    received_qty: int = Field(..., gt=0)
    unit_cost: Decimal = Field(default=Decimal("0.00"), ge=0)
    received_date: date | None = None
    notes: str | None = Field(default=None, max_length=300)

    @field_validator("vendor_code", "vendor_challan_no", "sku", "batch_number", mode="before")
    @classmethod
    def validate_required(cls, value: object) -> str:
        return clean_required_text(value)

    @field_validator("po_number", "store_code", "notes", mode="before")
    @classmethod
    def validate_optional(cls, value: object) -> str | None:
        return clean_optional_text(value)

    @field_validator("expiry_date")
    @classmethod
    def reject_expired(cls, value: date) -> date:
        if value <= date.today():
            raise ValueError("Batch expiry date must be in the future")
        return value


class GRNItemResponse(BaseModel):
    id: int
    po_item_id: int | None
    item_id: int
    sku: str
    item_name: str
    unit: str
    batch_id: int
    batch_number: str
    expiry_date: date
    ordered_qty: int | None
    received_qty: int
    shortage_qty: int
    unit_cost: Decimal
    line_total: Decimal


class GRNResponse(BaseModel):
    id: int
    grn_number: str
    store_id: int
    store_code: str
    store_name: str
    vendor_id: int
    vendor_code: str
    vendor_name: str
    purchase_order_id: int | None
    po_number: str | None
    vendor_challan_no: str
    received_by: int
    received_by_name: str
    received_date: date
    notes: str | None
    total_received_qty: int
    total_shortage_qty: int
    has_shortage: bool
    created_at: datetime
    updated_at: datetime
    items: list[GRNItemResponse]
