from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, Field, field_validator

from app.models.invoice import PaymentMethod


class InvoiceLineRequest(BaseModel):
    """Single item quantity requested during POS checkout (pricing is computed server-side)."""

    item_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)


class InvoiceCreateRequest(BaseModel):
    """POS checkout request payload."""

    customer_name: str = Field(default="Walk-in Customer", min_length=1, max_length=120)
    customer_phone: str | None = Field(default=None, max_length=20)
    discount: Decimal = Field(default=Decimal("0.00"), ge=0)
    payment_method: PaymentMethod = PaymentMethod.CASH
    items: list[InvoiceLineRequest] = Field(..., min_length=1)

    @field_validator("customer_name", mode="before")
    @classmethod
    def normalize_customer_name(cls, value: object) -> str:
        if value is None:
            return "Walk-in Customer"
        text = str(value).strip()
        return text or "Walk-in Customer"

    @field_validator("customer_phone", mode="before")
    @classmethod
    def normalize_customer_phone(cls, value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None


class InvoiceUpdateRequest(BaseModel):
    """Payload for updating customer details on an existing invoice."""

    customer_name: str | None = Field(default=None, min_length=1, max_length=120)
    customer_phone: str | None = Field(default=None, max_length=20)

    @field_validator("customer_name", mode="before")
    @classmethod
    def validate_customer_name(cls, value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            raise ValueError("Customer name cannot be blank")
        return text

    @field_validator("customer_phone", mode="before")
    @classmethod
    def normalize_optional_phone(cls, value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None


class SalesRefundLineRequest(BaseModel):
    """Single original invoice line and quantity to return."""

    invoice_item_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)
    restock: bool = True


class SalesRefundCreateRequest(BaseModel):
    """Request payload for creating a full or partial sales refund."""

    payment_method: PaymentMethod = PaymentMethod.CASH
    reason: str = Field(..., min_length=2, max_length=255)
    items: list[SalesRefundLineRequest] = Field(..., min_length=1)

    @field_validator("reason", mode="before")
    @classmethod
    def strip_reason(cls, value: object) -> str:
        if value is None:
            raise ValueError("Refund reason is required")
        text = str(value).strip()
        if len(text) < 2:
            raise ValueError("Refund reason must be at least 2 characters")
        return text


class SalesRefundItemResponse(BaseModel):
    """Returned line item recorded inside a sales refund."""

    id: int
    invoice_item_id: int
    item_id: int
    sku: str
    item_name: str
    unit: str
    batch_id: int
    batch_number: str
    expiry_date: date
    quantity: int
    restocked: bool
    unit_price: Decimal
    tax_amount: Decimal
    line_total: Decimal


class SalesRefundResponse(BaseModel):
    """Sales refund / credit note summary and line items."""

    id: int
    refund_number: str
    invoice_id: int
    invoice_number: str
    customer_name: str
    processed_by: int
    processed_by_name: str
    payment_method: PaymentMethod
    refund_subtotal: Decimal
    refund_tax_total: Decimal
    refund_total: Decimal
    reason: str
    created_at: datetime
    items: list[SalesRefundItemResponse]


class InvoiceItemResponse(BaseModel):
    """Batch-allocated line item returned inside an invoice detail response."""

    id: int
    item_id: int
    sku: str
    item_name: str
    unit: str
    batch_id: int
    batch_number: str
    expiry_date: date
    quantity: int
    refunded_quantity: int = 0
    remaining_quantity: int = 0
    unit_price: Decimal
    tax_amount: Decimal
    line_total: Decimal


class InvoiceSummaryResponse(BaseModel):
    """Invoice header summary used in lists and dashboard views."""

    id: int
    invoice_number: str
    customer_name: str
    customer_phone: str | None
    pharmacist_id: int
    pharmacist_name: str
    subtotal: Decimal
    tax_total: Decimal
    discount: Decimal
    grand_total: Decimal
    refunded_total: Decimal = Decimal("0.00")
    net_total: Decimal = Decimal("0.00")
    payment_method: PaymentMethod
    created_at: datetime


class InvoiceDetailResponse(InvoiceSummaryResponse):
    """Full invoice details including batch-level line items and refunds."""

    items: list[InvoiceItemResponse]
    refunds: list[SalesRefundResponse] = []
