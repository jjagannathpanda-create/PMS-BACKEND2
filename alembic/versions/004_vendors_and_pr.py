"""Add vendors and purchase requisitions tables

Revision ID: 004_vendors_and_pr
Revises: 003_stock_events_and_refunds
Create Date: 2026-12-12
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "004_vendors_and_pr"
down_revision: Union[str, None] = "003_stock_events_and_refunds"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE import_type ADD VALUE IF NOT EXISTS 'purchase_requisition'")

    requisition_status = postgresql.ENUM(
        "pending",
        "approved",
        "rejected",
        "converted",
        name="requisition_status",
        create_type=False,
    )
    requisition_status.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "vendors",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("code", sa.String(length=40), nullable=False),
        sa.Column("name", sa.String(length=180), nullable=False),
        sa.Column("contact_person", sa.String(length=120), nullable=True),
        sa.Column("phone", sa.String(length=30), nullable=True),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("gstin", sa.String(length=30), nullable=True),
        sa.Column("address", sa.String(length=300), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_vendors_id", "vendors", ["id"])
    op.create_index("ix_vendors_code", "vendors", ["code"], unique=True)
    op.create_index("ix_vendors_name", "vendors", ["name"])

    op.create_table(
        "purchase_requisitions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("pr_number", sa.String(length=40), nullable=False),
        sa.Column("requested_by", sa.Integer(), nullable=False),
        sa.Column("approved_by", sa.Integer(), nullable=True),
        sa.Column("status", requisition_status, nullable=False, server_default="pending"),
        sa.Column("needed_by", sa.Date(), nullable=True),
        sa.Column("notes", sa.String(length=300), nullable=True),
        sa.Column("rejection_reason", sa.String(length=300), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["approved_by"], ["users.id"]),
        sa.ForeignKeyConstraint(["requested_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_purchase_requisitions_id", "purchase_requisitions", ["id"])
    op.create_index("ix_purchase_requisitions_pr_number", "purchase_requisitions", ["pr_number"], unique=True)
    op.create_index("ix_purchase_requisitions_requested_by", "purchase_requisitions", ["requested_by"])
    op.create_index("ix_purchase_requisitions_approved_by", "purchase_requisitions", ["approved_by"])
    op.create_index("ix_purchase_requisitions_status", "purchase_requisitions", ["status"])
    op.create_index("ix_purchase_requisitions_created_at", "purchase_requisitions", ["created_at"])

    op.create_table(
        "purchase_requisition_items",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("requisition_id", sa.Integer(), nullable=False),
        sa.Column("item_id", sa.Integer(), nullable=False),
        sa.Column("requested_qty", sa.Integer(), nullable=False),
        sa.Column("notes", sa.String(length=255), nullable=True),
        sa.CheckConstraint("requested_qty > 0", name="ck_pr_item_positive_qty"),
        sa.ForeignKeyConstraint(["item_id"], ["items.id"]),
        sa.ForeignKeyConstraint(["requisition_id"], ["purchase_requisitions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("requisition_id", "item_id", name="uq_pr_item"),
    )
    op.create_index("ix_purchase_requisition_items_id", "purchase_requisition_items", ["id"])
    op.create_index("ix_purchase_requisition_items_requisition_id", "purchase_requisition_items", ["requisition_id"])
    op.create_index("ix_purchase_requisition_items_item_id", "purchase_requisition_items", ["item_id"])


def downgrade() -> None:
    op.drop_table("purchase_requisition_items")
    op.drop_table("purchase_requisitions")
    op.drop_table("vendors")
    sa.Enum(name="requisition_status").drop(op.get_bind(), checkfirst=True)
