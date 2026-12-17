from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.models.transfer import TransferStatus
from app.schemas._validators import clean_optional_text


class TransferLineCreateInput(BaseModel):
    item_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)
    notes: str | None = Field(default=None, max_length=255)

    @field_validator("notes", mode="before")
    @classmethod
    def validate_notes(cls, value: object) -> str | None:
        return clean_optional_text(value)


class TransferCreateRequest(BaseModel):
    mode: Literal["request", "direct_send"] = "request"
    notes: str | None = Field(default=None, max_length=300)
    items: list[TransferLineCreateInput] = Field(..., min_length=1)

    @field_validator("notes", mode="before")
    @classmethod
    def validate_notes(cls, value: object) -> str | None:
        return clean_optional_text(value)


class TransferDispatchBatchInput(BaseModel):
    batch_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)


class TransferDispatchLineInput(BaseModel):
    item_id: int = Field(..., gt=0)
    quantity: int = Field(..., ge=0)
    batches: list[TransferDispatchBatchInput] | None = None
    notes: str | None = Field(default=None, max_length=255)

    @field_validator("notes", mode="before")
    @classmethod
    def validate_notes(cls, value: object) -> str | None:
        return clean_optional_text(value)


class TransferDispatchRequest(BaseModel):
    notes: str | None = Field(default=None, max_length=300)
    items: list[TransferDispatchLineInput] | None = None

    @field_validator("notes", mode="before")
    @classmethod
    def validate_notes(cls, value: object) -> str | None:
        return clean_optional_text(value)


class TransferReceiveLineInput(BaseModel):
    transfer_item_id: int = Field(..., gt=0)
    received_qty: int = Field(..., ge=0)
    notes: str | None = Field(default=None, max_length=255)

    @field_validator("notes", mode="before")
    @classmethod
    def validate_notes(cls, value: object) -> str | None:
        return clean_optional_text(value)


class TransferReceiveRequest(BaseModel):
    notes: str | None = Field(default=None, max_length=300)
    items: list[TransferReceiveLineInput] | None = None

    @field_validator("notes", mode="before")
    @classmethod
    def validate_notes(cls, value: object) -> str | None:
        return clean_optional_text(value)


class TransferCancelRequest(BaseModel):
    notes: str | None = Field(default=None, max_length=300)

    @field_validator("notes", mode="before")
    @classmethod
    def validate_notes(cls, value: object) -> str | None:
        return clean_optional_text(value)


class TransferItemResponse(BaseModel):
    id: int
    item_id: int
    sku: str
    item_name: str
    unit: str
    source_batch_id: int | None
    batch_number: str | None
    expiry_date: date | None
    unit_cost: Decimal
    requested_qty: int
    dispatched_qty: int
    received_qty: int
    shortage_qty: int
    notes: str | None


class TransferResponse(BaseModel):
    id: int
    transfer_number: str
    from_store_id: int
    from_store_code: str
    from_store_name: str
    to_store_id: int
    to_store_code: str
    to_store_name: str
    status: TransferStatus
    requested_by: int
    requested_by_name: str
    dispatched_by: int | None
    dispatched_by_name: str | None
    received_by: int | None
    received_by_name: str | None
    requested_at: datetime
    dispatched_at: datetime | None
    arrived_at: datetime | None
    notes: str | None
    total_requested_qty: int
    total_dispatched_qty: int
    total_received_qty: int
    created_at: datetime
    updated_at: datetime
    items: list[TransferItemResponse]
