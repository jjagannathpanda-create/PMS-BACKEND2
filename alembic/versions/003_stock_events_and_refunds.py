"""Add stock_events, sales_refunds, and sales_refund_items tables

Revision ID: 003_stock_events_and_refunds
Revises: 002_add_updated_at
Create Date: 2026-12-10
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "003_stock_events_and_refunds"
down_revision: Union[str, None] = "002_add_updated_at"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    stock_event_type = postgresql.ENUM(
        "stock_in",
        "sale",
        "adjustment",
        "expired_disposal",
        "refund_restock",
        name="stock_event_type",
        create_type=False,
    )
    stock_event_type.create(op.get_bind(), checkfirst=True)

    payment_method_enum = postgresql.ENUM(
        "cash",
        "upi",
        "card",
        name="payment_method",
        create_type=False,
    )

    op.create_table(
        "stock_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("item_id", sa.Integer(), nullable=False),
        sa.Column("batch_id", sa.Integer(), nullable=False),
        sa.Column("performed_by", sa.Integer(), nullable=False),
        sa.Column("event_type", stock_event_type, nullable=False),
        sa.Column("quantity_delta", sa.Integer(), nullable=False),
        sa.Column("quantity_before", sa.Integer(), nullable=False),
        sa.Column("quantity_after", sa.Integer(), nullable=False),
        sa.Column("reference", sa.String(length=120), nullable=True),
        sa.Column("notes", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["batch_id"], ["stock_batches.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["item_id"], ["items.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["performed_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_stock_events_id", "stock_events", ["id"])
    op.create_index("ix_stock_events_item_id", "stock_events", ["item_id"])
    op.create_index("ix_stock_events_batch_id", "stock_events", ["batch_id"])
    op.create_index("ix_stock_events_performed_by", "stock_events", ["performed_by"])
    op.create_index("ix_stock_events_event_type", "stock_events", ["event_type"])
    op.create_index("ix_stock_events_created_at", "stock_events", ["created_at"])

    op.create_table(
        "sales_refunds",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("refund_number", sa.String(length=40), nullable=False),
        sa.Column("invoice_id", sa.Integer(), nullable=False),
        sa.Column("processed_by", sa.Integer(), nullable=False),
        sa.Column("payment_method", payment_method_enum, nullable=False),
        sa.Column("refund_subtotal", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("refund_tax_total", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("refund_total", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("reason", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["invoice_id"], ["invoices.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["processed_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_sales_refunds_id", "sales_refunds", ["id"])
    op.create_index(
        "ix_sales_refunds_refund_number", "sales_refunds", ["refund_number"], unique=True
    )
    op.create_index("ix_sales_refunds_invoice_id", "sales_refunds", ["invoice_id"])
    op.create_index("ix_sales_refunds_processed_by", "sales_refunds", ["processed_by"])
    op.create_index("ix_sales_refunds_created_at", "sales_refunds", ["created_at"])

    op.create_table(
        "sales_refund_items",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("refund_id", sa.Integer(), nullable=False),
        sa.Column("invoice_item_id", sa.Integer(), nullable=False),
        sa.Column("item_id", sa.Integer(), nullable=False),
        sa.Column("batch_id", sa.Integer(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("restocked", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("unit_price", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("tax_amount", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("line_total", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.CheckConstraint("quantity > 0", name="ck_sales_refund_item_positive_qty"),
        sa.ForeignKeyConstraint(["batch_id"], ["stock_batches.id"]),
        sa.ForeignKeyConstraint(
            ["invoice_item_id"], ["invoice_items.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["item_id"], ["items.id"]),
        sa.ForeignKeyConstraint(
            ["refund_id"], ["sales_refunds.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_sales_refund_items_id", "sales_refund_items", ["id"])
    op.create_index("ix_sales_refund_items_refund_id", "sales_refund_items", ["refund_id"])
    op.create_index(
        "ix_sales_refund_items_invoice_item_id",
        "sales_refund_items",
        ["invoice_item_id"],
    )
    op.create_index("ix_sales_refund_items_item_id", "sales_refund_items", ["item_id"])
    op.create_index("ix_sales_refund_items_batch_id", "sales_refund_items", ["batch_id"])


def downgrade() -> None:
    op.drop_table("sales_refund_items")
    op.drop_table("sales_refunds")
    op.drop_table("stock_events")
    sa.Enum(name="stock_event_type").drop(op.get_bind(), checkfirst=True)
