from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class RequisitionStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    CONVERTED = "converted"


class PurchaseRequisition(Base):
    """Internal Purchase Requisition (PR) raised by Pharmacist for Admin approval."""

    __tablename__ = "purchase_requisitions"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    pr_number: Mapped[str] = mapped_column(String(40), unique=True, index=True, nullable=False)
    requested_by: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True, nullable=True)
    status: Mapped[RequisitionStatus] = mapped_column(
        Enum(
            RequisitionStatus,
            name="requisition_status",
            values_callable=lambda obj: [e.value for e in obj],
        ),
        index=True,
        nullable=False,
        default=RequisitionStatus.PENDING,
    )
    needed_by: Mapped[date | None] = mapped_column(Date, nullable=True)
    notes: Mapped[str | None] = mapped_column(String(300), nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    requester = relationship("User", foreign_keys=[requested_by])
    approver = relationship("User", foreign_keys=[approved_by])
    items = relationship(
        "PurchaseRequisitionItem",
        back_populates="requisition",
        cascade="all, delete-orphan",
        order_by="PurchaseRequisitionItem.id",
    )


class PurchaseRequisitionItem(Base):
    """Individual medicine line requested in a Purchase Requisition."""

    __tablename__ = "purchase_requisition_items"
    __table_args__ = (
        UniqueConstraint("requisition_id", "item_id", name="uq_pr_item"),
        CheckConstraint("requested_qty > 0", name="ck_pr_item_positive_qty"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    requisition_id: Mapped[int] = mapped_column(
        ForeignKey("purchase_requisitions.id", ondelete="CASCADE"), index=True, nullable=False
    )
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"), index=True, nullable=False)
    requested_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    notes: Mapped[str | None] = mapped_column(String(255), nullable=True)

    requisition = relationship("PurchaseRequisition", back_populates="items")
    item = relationship("Item")
