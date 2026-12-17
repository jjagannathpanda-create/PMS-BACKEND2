from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class GoodsReceipt(Base):
    """Goods Receipt Note (GRN) recording physical stock delivery against a PO or direct."""

    __tablename__ = "goods_receipts"
    __table_args__ = (
        UniqueConstraint("vendor_id", "vendor_challan_no", name="uq_vendor_challan_no"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    grn_number: Mapped[str] = mapped_column(String(40), unique=True, index=True, nullable=False)
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id"), index=True, nullable=False)
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id"), index=True, nullable=False)
    purchase_order_id: Mapped[int | None] = mapped_column(
        ForeignKey("purchase_orders.id"), index=True, nullable=True
    )
    vendor_challan_no: Mapped[str] = mapped_column(String(80), nullable=False)
    received_by: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    received_date: Mapped[date] = mapped_column(Date, nullable=False)
    notes: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    store = relationship("Store")
    vendor = relationship("Vendor")
    purchase_order = relationship("PurchaseOrder")
    receiver = relationship("User")
    items = relationship(
        "GoodsReceiptItem",
        back_populates="goods_receipt",
        cascade="all, delete-orphan",
        order_by="GoodsReceiptItem.id",
    )


class GoodsReceiptItem(Base):
    """Batch-level physical line received under a Goods Receipt Note (GRN)."""

    __tablename__ = "goods_receipt_items"
    __table_args__ = (
        CheckConstraint("received_qty > 0", name="ck_grn_item_positive_qty"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    grn_id: Mapped[int] = mapped_column(
        ForeignKey("goods_receipts.id", ondelete="CASCADE"), index=True, nullable=False
    )
    po_item_id: Mapped[int | None] = mapped_column(
        ForeignKey("purchase_order_items.id"), index=True, nullable=True
    )
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"), index=True, nullable=False)
    batch_id: Mapped[int] = mapped_column(ForeignKey("stock_batches.id"), index=True, nullable=False)
    batch_number: Mapped[str] = mapped_column(String(80), nullable=False)
    expiry_date: Mapped[date] = mapped_column(Date, nullable=False)
    ordered_qty: Mapped[int | None] = mapped_column(Integer, nullable=True)
    received_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_cost: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False, default=Decimal("0.00"))
    line_total: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))

    goods_receipt = relationship("GoodsReceipt", back_populates="items")
    po_item = relationship("PurchaseOrderItem")
    item = relationship("Item")
    batch = relationship("StockBatch")
