from datetime import datetime
from enum import StrEnum

from sqlalchemy import Boolean, DateTime, Enum, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class StoreType(StrEnum):
    PHARMACY = "pharmacy"
    WAREHOUSE = "warehouse"


class Store(Base):
    """Connected physical storage location (Pharmacy Store or Warehouse)."""

    __tablename__ = "stores"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    store_type: Mapped[StoreType] = mapped_column(
        Enum(
            StoreType,
            name="store_type",
            values_callable=lambda obj: [e.value for e in obj],
        ),
        nullable=False,
    )
    is_sellable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    address: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    batches = relationship("StockBatch", back_populates="store")
