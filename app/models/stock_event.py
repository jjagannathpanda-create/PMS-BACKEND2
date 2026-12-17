from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, Enum, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class StockEventType(StrEnum):
    STOCK_IN = "stock_in"
    SALE = "sale"
    ADJUSTMENT = "adjustment"
    EXPIRED_DISPOSAL = "expired_disposal"
    REFUND_RESTOCK = "refund_restock"
    TRANSFER_OUT = "transfer_out"
    TRANSFER_IN = "transfer_in"


class StockEvent(Base):
    """Immutable inventory ledger entry recording every batch quantity change."""

    __tablename__ = "stock_events"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    store_id: Mapped[int | None] = mapped_column(
        ForeignKey("stores.id"), index=True, nullable=True
    )
    item_id: Mapped[int] = mapped_column(
        ForeignKey("items.id", ondelete="CASCADE"), index=True, nullable=False
    )
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("stock_batches.id", ondelete="CASCADE"), index=True, nullable=False
    )
    performed_by: Mapped[int] = mapped_column(
        ForeignKey("users.id"), index=True, nullable=False
    )
    event_type: Mapped[StockEventType] = mapped_column(
        Enum(
            StockEventType,
            name="stock_event_type",
            values_callable=lambda obj: [e.value for e in obj],
        ),
        index=True,
        nullable=False,
    )
    quantity_delta: Mapped[int] = mapped_column(Integer, nullable=False)
    quantity_before: Mapped[int] = mapped_column(Integer, nullable=False)
    quantity_after: Mapped[int] = mapped_column(Integer, nullable=False)
    reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    notes: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True, nullable=False
    )

    store = relationship("Store")
    item = relationship("Item")
    batch = relationship("StockBatch")
    actor = relationship("User")
