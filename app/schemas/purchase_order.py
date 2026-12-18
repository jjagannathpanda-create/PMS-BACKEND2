from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.models.purchase_order import PurchaseOrderStatus
from app.schemas._validators import clean_optional_text, clean_required_text


class POLineInput(BaseModel):
    item_id: int = Field(..., gt=0)
    ordered_qty: int = Field(..., gt=0)
    expected_unit_cost: Decimal = Field(default=Decimal("0.00"), ge=0)


class POCreateRequest(BaseModel):
    vendor_id: int = Field(..., gt=0)
    requisition_id: int | None = Field(default=None, gt=0)
    expected_date: date | None = None
    notes: str | None = Field(default=None, max_length=300)
    status: PurchaseOrderStatus = PurchaseOrderStatus.DRAFT
    items: list[POLineInput] = Field(..., min_length=1)

    @field_validator("notes", mode="before")
    @classmethod
    def validate_notes(cls, value: object) -> str | None:
        return clean_optional_text(value)

    @model_validator(mode="after")
    def validate_po(self) -> "POCreateRequest":
        if self.status not in (PurchaseOrderStatus.DRAFT, PurchaseOrderStatus.SENT):
            raise ValueError("Initial PO status must be 'draft' or 'sent'")
        ids = [line.item_id for line in self.items]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate medicines are not allowed in the same Purchase Order")
        return self


class POUpdateRequest(BaseModel):
    vendor_id: int | None = Field(default=None, gt=0)
    expected_date: date | None = None
    notes: str | None = Field(default=None, max_length=300)
    status: PurchaseOrderStatus | None = None
    items: list[POLineInput] | None = Field(default=None, min_length=1)

    @field_validator("notes", mode="before")
    @classmethod
    def validate_notes(cls, value: object) -> str | None:
        return clean_optional_text(value)

    @model_validator(mode="after")
    def validate_unique_items(self) -> "POUpdateRequest":
        if self.items is not None:
            ids = [line.item_id for line in self.items]
            if len(ids) != len(set(ids)):
                raise ValueError("Duplicate medicines are not allowed in the same Purchase Order")
        return self


class POImportRow(BaseModel):
    po_reference: str = Field(..., min_length=1, max_length=40)
    vendor_code: str = Field(..., min_length=1, max_length=40)
    sku: str = Field(..., min_length=1, max_length=64)
    ordered_qty: int = Field(..., gt=0)
    expected_unit_cost: Decimal = Field(default=Decimal("0.00"), ge=0)
    expected_date: date | None = None
    notes: str | None = Field(default=None, max_length=300)

    @field_validator("po_reference", "vendor_code", "sku", mode="before")
    @classmethod
    def validate_required(cls, value: object) -> str:
        return clean_required_text(value)

    @field_validator("notes", mode="before")
    @classmethod
    def validate_notes(cls, value: object) -> str | None:
        return clean_optional_text(value)


class POItemResponse(BaseModel):
    id: int
    item_id: int
    sku: str
    item_name: str
    unit: str
    ordered_qty: int
    received_qty: int
    pending_qty: int
    expected_unit_cost: Decimal
    line_total: Decimal


class POResponse(BaseModel):
    id: int
    po_number: str
    vendor_id: int
    vendor_code: str
    vendor_name: str
    requisition_id: int | None
    pr_number: str | None
    created_by: int
    created_by_name: str
    status: PurchaseOrderStatus
    expected_date: date | None
    notes: str | None
    total_amount: Decimal
    created_at: datetime
    updated_at: datetime
    items: list[POItemResponse]


class VendorLastPriceInfo(BaseModel):
    unit_cost: Decimal
    source: Literal["grn", "po"]
    reference: str
    recorded_date: date
