from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    Date,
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


class TransferStatus(StrEnum):
    REQUESTED = "requested"
    IN_TRANSIT = "in_transit"
    ARRIVED = "arrived"
    CANCELLED = "cancelled"


class StockTransfer(Base):
    """Inter-store stock movement from Warehouse to Pharmacy Store."""

    __tablename__ = "stock_transfers"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    transfer_number: Mapped[str] = mapped_column(
        String(40), unique=True, index=True, nullable=False
    )
    from_store_id: Mapped[int] = mapped_column(
        ForeignKey("stores.id"), index=True, nullable=False
    )
    to_store_id: Mapped[int] = mapped_column(
        ForeignKey("stores.id"), index=True, nullable=False
    )
    status: Mapped[TransferStatus] = mapped_column(
        Enum(
            TransferStatus,
            name="transfer_status",
            values_callable=lambda obj: [e.value for e in obj],
        ),
        index=True,
        nullable=False,
        default=TransferStatus.REQUESTED,
    )
    requested_by: Mapped[int] = mapped_column(
        ForeignKey("users.id"), index=True, nullable=False
    )
    dispatched_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), index=True, nullable=True
    )
    received_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), index=True, nullable=True
    )
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    dispatched_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    arrived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    notes: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    from_store = relationship("Store", foreign_keys=[from_store_id])
    to_store = relationship("Store", foreign_keys=[to_store_id])
    requester = relationship("User", foreign_keys=[requested_by])
    dispatcher = relationship("User", foreign_keys=[dispatched_by])
    receiver = relationship("User", foreign_keys=[received_by])
    items = relationship(
        "StockTransferItem",
        back_populates="transfer",
        cascade="all, delete-orphan",
        order_by="StockTransferItem.id",
    )


class StockTransferItem(Base):
    """Line item or batch allocation inside a StockTransfer."""

    __tablename__ = "stock_transfer_items"
    __table_args__ = (
        CheckConstraint("requested_qty >= 0", name="ck_transfer_item_non_neg_req"),
        CheckConstraint("dispatched_qty >= 0", name="ck_transfer_item_non_neg_disp"),
        CheckConstraint("received_qty >= 0", name="ck_transfer_item_non_neg_recv"),
        CheckConstraint(
            "requested_qty > 0 OR dispatched_qty > 0",
            name="ck_transfer_item_positive_qty",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    transfer_id: Mapped[int] = mapped_column(
        ForeignKey("stock_transfers.id", ondelete="CASCADE"), index=True, nullable=False
    )
    item_id: Mapped[int] = mapped_column(
        ForeignKey("items.id"), index=True, nullable=False
    )
    source_batch_id: Mapped[int | None] = mapped_column(
        ForeignKey("stock_batches.id"), index=True, nullable=True
    )
    batch_number: Mapped[str | None] = mapped_column(String(80), nullable=True)
    expiry_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    unit_cost: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), nullable=False, default=Decimal("0.00")
    )
    requested_qty: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    dispatched_qty: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    received_qty: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    notes: Mapped[str | None] = mapped_column(String(255), nullable=True)

    transfer = relationship("StockTransfer", back_populates="items")
    item = relationship("Item")
    source_batch = relationship("StockBatch")
