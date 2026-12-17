from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.invoice import PaymentMethod


class SalesRefund(Base):
    """Sales refund / credit note header linked to an original invoice."""

    __tablename__ = "sales_refunds"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    refund_number: Mapped[str] = mapped_column(
        String(40), unique=True, index=True, nullable=False
    )
    invoice_id: Mapped[int] = mapped_column(
        ForeignKey("invoices.id", ondelete="CASCADE"), index=True, nullable=False
    )
    processed_by: Mapped[int] = mapped_column(
        ForeignKey("users.id"), index=True, nullable=False
    )
    payment_method: Mapped[PaymentMethod] = mapped_column(
        Enum(
            PaymentMethod,
            name="payment_method",
            values_callable=lambda obj: [e.value for e in obj],
            create_type=False,
        ),
        nullable=False,
        default=PaymentMethod.CASH,
    )
    refund_subtotal: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    refund_tax_total: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    refund_total: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    reason: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True, nullable=False
    )

    invoice = relationship("Invoice", back_populates="refunds")
    processor = relationship("User")
    items = relationship(
        "SalesRefundItem",
        back_populates="refund",
        cascade="all, delete-orphan",
        order_by="SalesRefundItem.id",
    )


class SalesRefundItem(Base):
    """Individual item/batch line refunded against an original invoice item."""

    __tablename__ = "sales_refund_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_sales_refund_item_positive_qty"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    refund_id: Mapped[int] = mapped_column(
        ForeignKey("sales_refunds.id", ondelete="CASCADE"), index=True, nullable=False
    )
    invoice_item_id: Mapped[int] = mapped_column(
        ForeignKey("invoice_items.id", ondelete="CASCADE"), index=True, nullable=False
    )
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"), index=True, nullable=False)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("stock_batches.id"), index=True, nullable=False
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    restocked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    tax_amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    line_total: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)

    refund = relationship("SalesRefund", back_populates="items")
    invoice_item = relationship("InvoiceItem", back_populates="refund_items")
    item = relationship("Item")
    batch = relationship("StockBatch")
