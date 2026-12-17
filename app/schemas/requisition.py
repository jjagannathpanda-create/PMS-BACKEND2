from datetime import date, datetime

from pydantic import BaseModel, Field, field_validator, model_validator

from app.models.requisition import RequisitionStatus
from app.schemas._validators import clean_optional_text, clean_required_text


class PRLineInput(BaseModel):
    item_id: int = Field(..., gt=0)
    requested_qty: int = Field(..., gt=0)
    notes: str | None = Field(default=None, max_length=255)

    @field_validator("notes", mode="before")
    @classmethod
    def validate_notes(cls, value: object) -> str | None:
        return clean_optional_text(value)


class PRCreateRequest(BaseModel):
    needed_by: date | None = None
    notes: str | None = Field(default=None, max_length=300)
    items: list[PRLineInput] = Field(..., min_length=1)

    @field_validator("notes", mode="before")
    @classmethod
    def validate_notes(cls, value: object) -> str | None:
        return clean_optional_text(value)

    @model_validator(mode="after")
    def validate_unique_items(self) -> "PRCreateRequest":
        ids = [line.item_id for line in self.items]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate medicines are not allowed in the same requisition")
        return self


class PRUpdateRequest(BaseModel):
    needed_by: date | None = None
    notes: str | None = Field(default=None, max_length=300)
    items: list[PRLineInput] | None = Field(default=None, min_length=1)

    @field_validator("notes", mode="before")
    @classmethod
    def validate_notes(cls, value: object) -> str | None:
        return clean_optional_text(value)

    @model_validator(mode="after")
    def validate_unique_items(self) -> "PRUpdateRequest":
        if self.items is not None:
            ids = [line.item_id for line in self.items]
            if len(ids) != len(set(ids)):
                raise ValueError("Duplicate medicines are not allowed in the same requisition")
        return self


class PRRejectRequest(BaseModel):
    reason: str = Field(..., min_length=2, max_length=300)

    @field_validator("reason", mode="before")
    @classmethod
    def validate_reason(cls, value: object) -> str:
        return clean_required_text(value, "Rejection reason")


class PRImportRow(BaseModel):
    sku: str = Field(..., min_length=1, max_length=64)
    requested_qty: int = Field(..., gt=0)
    notes: str | None = Field(default=None, max_length=255)

    @field_validator("sku", mode="before")
    @classmethod
    def validate_sku(cls, value: object) -> str:
        return clean_required_text(value, "SKU")

    @field_validator("notes", mode="before")
    @classmethod
    def validate_notes(cls, value: object) -> str | None:
        return clean_optional_text(value)


class PRItemResponse(BaseModel):
    id: int
    item_id: int
    sku: str
    item_name: str
    unit: str
    requested_qty: int
    notes: str | None


class PRResponse(BaseModel):
    id: int
    pr_number: str
    requested_by: int
    requested_by_name: str
    approved_by: int | None
    approved_by_name: str | None
    status: RequisitionStatus
    needed_by: date | None
    notes: str | None
    rejection_reason: str | None
    created_at: datetime
    updated_at: datetime
    items: list[PRItemResponse]
