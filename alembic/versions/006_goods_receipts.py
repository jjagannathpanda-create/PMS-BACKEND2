"""Add goods_receipts and goods_receipt_items tables

Revision ID: 006_goods_receipts
Revises: 005_purchase_orders
Create Date: 2026-12-12
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "006_goods_receipts"
down_revision: Union[str, None] = "005_purchase_orders"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE import_type ADD VALUE IF NOT EXISTS 'grn'")

    op.create_table(
        "goods_receipts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("grn_number", sa.String(length=40), nullable=False),
        sa.Column("vendor_id", sa.Integer(), nullable=False),
        sa.Column("purchase_order_id", sa.Integer(), nullable=True),
        sa.Column("vendor_challan_no", sa.String(length=80), nullable=False),
        sa.Column("received_by", sa.Integer(), nullable=False),
        sa.Column("received_date", sa.Date(), nullable=False),
        sa.Column("notes", sa.String(length=300), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["purchase_order_id"], ["purchase_orders.id"]),
        sa.ForeignKeyConstraint(["received_by"], ["users.id"]),
        sa.ForeignKeyConstraint(["vendor_id"], ["vendors.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("vendor_id", "vendor_challan_no", name="uq_vendor_challan_no"),
    )
    op.create_index("ix_goods_receipts_id", "goods_receipts", ["id"])
    op.create_index("ix_goods_receipts_grn_number", "goods_receipts", ["grn_number"], unique=True)
    op.create_index("ix_goods_receipts_vendor_id", "goods_receipts", ["vendor_id"])
    op.create_index("ix_goods_receipts_purchase_order_id", "goods_receipts", ["purchase_order_id"])
    op.create_index("ix_goods_receipts_received_by", "goods_receipts", ["received_by"])
    op.create_index("ix_goods_receipts_created_at", "goods_receipts", ["created_at"])

    op.create_table(
        "goods_receipt_items",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("grn_id", sa.Integer(), nullable=False),
        sa.Column("po_item_id", sa.Integer(), nullable=True),
        sa.Column("item_id", sa.Integer(), nullable=False),
        sa.Column("batch_id", sa.Integer(), nullable=False),
        sa.Column("batch_number", sa.String(length=80), nullable=False),
        sa.Column("expiry_date", sa.Date(), nullable=False),
        sa.Column("ordered_qty", sa.Integer(), nullable=True),
        sa.Column("received_qty", sa.Integer(), nullable=False),
        sa.Column("unit_cost", sa.Numeric(precision=10, scale=2), nullable=False, server_default="0.00"),
        sa.Column("line_total", sa.Numeric(precision=12, scale=2), nullable=False, server_default="0.00"),
        sa.CheckConstraint("received_qty > 0", name="ck_grn_item_positive_qty"),
        sa.ForeignKeyConstraint(["batch_id"], ["stock_batches.id"]),
        sa.ForeignKeyConstraint(["grn_id"], ["goods_receipts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["item_id"], ["items.id"]),
        sa.ForeignKeyConstraint(["po_item_id"], ["purchase_order_items.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_goods_receipt_items_id", "goods_receipt_items", ["id"])
    op.create_index("ix_goods_receipt_items_grn_id", "goods_receipt_items", ["grn_id"])
    op.create_index("ix_goods_receipt_items_po_item_id", "goods_receipt_items", ["po_item_id"])
    op.create_index("ix_goods_receipt_items_item_id", "goods_receipt_items", ["item_id"])
    op.create_index("ix_goods_receipt_items_batch_id", "goods_receipt_items", ["batch_id"])


def downgrade() -> None:
    op.drop_table("goods_receipt_items")
    op.drop_table("goods_receipts")
