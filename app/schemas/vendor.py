from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas._validators import clean_optional_text, clean_required_text


class VendorCreateRequest(BaseModel):
    """Payload to create a wholesale vendor."""

    code: str = Field(..., min_length=1, max_length=40)
    name: str = Field(..., min_length=1, max_length=180)
    contact_person: str | None = Field(default=None, max_length=120)
    phone: str | None = Field(default=None, max_length=30)
    email: str | None = Field(default=None, max_length=255)
    gstin: str | None = Field(default=None, max_length=30)
    address: str | None = Field(default=None, max_length=300)
    is_active: bool = True

    @field_validator("code", "name", mode="before")
    @classmethod
    def validate_required(cls, value: object) -> str:
        return clean_required_text(value)

    @field_validator("contact_person", "phone", "email", "gstin", "address", mode="before")
    @classmethod
    def validate_optional(cls, value: object) -> str | None:
        return clean_optional_text(value)


class VendorUpdateRequest(BaseModel):
    """Payload to update an existing vendor."""

    code: str | None = Field(default=None, min_length=1, max_length=40)
    name: str | None = Field(default=None, min_length=1, max_length=180)
    contact_person: str | None = Field(default=None, max_length=120)
    phone: str | None = Field(default=None, max_length=30)
    email: str | None = Field(default=None, max_length=255)
    gstin: str | None = Field(default=None, max_length=30)
    address: str | None = Field(default=None, max_length=300)
    is_active: bool | None = None

    @field_validator("code", "name", mode="before")
    @classmethod
    def validate_opt_required(cls, value: object) -> str | None:
        if value is None:
            return None
        return clean_required_text(value)

    @field_validator("contact_person", "phone", "email", "gstin", "address", mode="before")
    @classmethod
    def validate_nullable(cls, value: object) -> str | None:
        return clean_optional_text(value)


class VendorResponse(BaseModel):
    """Public vendor record returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    contact_person: str | None
    phone: str | None
    email: str | None
    gstin: str | None
    address: str | None
    is_active: bool
    created_at: datetime
    updated_at: datetime
