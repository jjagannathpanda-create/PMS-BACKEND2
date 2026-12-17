"""Add stores, stock_transfers, stock_transfer_items and scope batches/GRNs by store

Revision ID: 007_stores_and_transfers
Revises: 006_goods_receipts
Create Date: 2026-12-16
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "007_stores_and_transfers"
down_revision: Union[str, None] = "006_goods_receipts"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE stock_event_type ADD VALUE IF NOT EXISTS 'transfer_out'")
        op.execute("ALTER TYPE stock_event_type ADD VALUE IF NOT EXISTS 'transfer_in'")

    store_type_enum = postgresql.ENUM(
        "pharmacy",
        "warehouse",
        name="store_type",
        create_type=False,
    )
    store_type_enum.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "stores",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("code", sa.String(length=40), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("store_type", store_type_enum, nullable=False),
        sa.Column("is_sellable", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("address", sa.String(length=300), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_stores_id", "stores", ["id"])
    op.create_index("ix_stores_code", "stores", ["code"], unique=True)

    # Seed the two connected stores: Pharmacy Store (sellable) & Warehouse (reserve storage).
    op.execute(
        """
        INSERT INTO stores (code, name, store_type, is_sellable, is_active, address)
        VALUES
            ('PHARMACY', 'Pharmacy Store', 'pharmacy', true, true, 'Main Retail Pharmacy Counter'),
            ('WAREHOUSE', 'Warehouse', 'warehouse', false, true, 'Central Medicine Storage Warehouse')
        """
    )

    # Scope stock_batches by store_id and assign all existing stock to Pharmacy Store.
    op.add_column("stock_batches", sa.Column("store_id", sa.Integer(), nullable=True))
    op.execute(
        """
        UPDATE stock_batches
        SET store_id = (SELECT id FROM stores WHERE code = 'PHARMACY' LIMIT 1)
        """
    )
    op.alter_column("stock_batches", "store_id", nullable=False)
    op.create_foreign_key(
        "fk_stock_batches_store_id", "stock_batches", "stores", ["store_id"], ["id"]
    )
    op.create_index("ix_stock_batches_store_id", "stock_batches", ["store_id"])
    op.drop_constraint("uq_item_batch_number", "stock_batches", type_="unique")
    op.create_unique_constraint(
        "uq_store_item_batch_number", "stock_batches", ["store_id", "item_id", "batch_number"]
    )

    # Scope stock_events by store_id (nullable for legacy compatibility, backfilled to PHARMACY).
    op.add_column("stock_events", sa.Column("store_id", sa.Integer(), nullable=True))
    op.execute(
        """
        UPDATE stock_events
        SET store_id = (SELECT id FROM stores WHERE code = 'PHARMACY' LIMIT 1)
        """
    )
    op.create_foreign_key(
        "fk_stock_events_store_id", "stock_events", "stores", ["store_id"], ["id"]
    )
    op.create_index("ix_stock_events_store_id", "stock_events", ["store_id"])

    # Track destination store on goods_receipts (existing GRNs backfilled to PHARMACY).
    op.add_column("goods_receipts", sa.Column("store_id", sa.Integer(), nullable=True))
    op.execute(
        """
        UPDATE goods_receipts
        SET store_id = (SELECT id FROM stores WHERE code = 'PHARMACY' LIMIT 1)
        """
    )
    op.alter_column("goods_receipts", "store_id", nullable=False)
    op.create_foreign_key(
        "fk_goods_receipts_store_id", "goods_receipts", "stores", ["store_id"], ["id"]
    )
    op.create_index("ix_goods_receipts_store_id", "goods_receipts", ["store_id"])

    transfer_status_enum = postgresql.ENUM(
        "requested",
        "in_transit",
        "arrived",
        "cancelled",
        name="transfer_status",
        create_type=False,
    )
    transfer_status_enum.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "stock_transfers",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("transfer_number", sa.String(length=40), nullable=False),
        sa.Column("from_store_id", sa.Integer(), nullable=False),
        sa.Column("to_store_id", sa.Integer(), nullable=False),
        sa.Column("status", transfer_status_enum, nullable=False, server_default="requested"),
        sa.Column("requested_by", sa.Integer(), nullable=False),
        sa.Column("dispatched_by", sa.Integer(), nullable=True),
        sa.Column("received_by", sa.Integer(), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("arrived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.String(length=300), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["dispatched_by"], ["users.id"]),
        sa.ForeignKeyConstraint(["from_store_id"], ["stores.id"]),
        sa.ForeignKeyConstraint(["received_by"], ["users.id"]),
        sa.ForeignKeyConstraint(["requested_by"], ["users.id"]),
        sa.ForeignKeyConstraint(["to_store_id"], ["stores.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_stock_transfers_id", "stock_transfers", ["id"])
    op.create_index("ix_stock_transfers_transfer_number", "stock_transfers", ["transfer_number"], unique=True)
    op.create_index("ix_stock_transfers_from_store_id", "stock_transfers", ["from_store_id"])
    op.create_index("ix_stock_transfers_to_store_id", "stock_transfers", ["to_store_id"])
    op.create_index("ix_stock_transfers_status", "stock_transfers", ["status"])
    op.create_index("ix_stock_transfers_requested_by", "stock_transfers", ["requested_by"])
    op.create_index("ix_stock_transfers_dispatched_by", "stock_transfers", ["dispatched_by"])
    op.create_index("ix_stock_transfers_received_by", "stock_transfers", ["received_by"])
    op.create_index("ix_stock_transfers_created_at", "stock_transfers", ["created_at"])

    op.create_table(
        "stock_transfer_items",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("transfer_id", sa.Integer(), nullable=False),
        sa.Column("item_id", sa.Integer(), nullable=False),
        sa.Column("source_batch_id", sa.Integer(), nullable=True),
        sa.Column("batch_number", sa.String(length=80), nullable=True),
        sa.Column("expiry_date", sa.Date(), nullable=True),
        sa.Column("unit_cost", sa.Numeric(precision=10, scale=2), nullable=False, server_default="0.00"),
        sa.Column("requested_qty", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("dispatched_qty", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("received_qty", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("notes", sa.String(length=255), nullable=True),
        sa.CheckConstraint("requested_qty >= 0", name="ck_transfer_item_non_neg_req"),
        sa.CheckConstraint("dispatched_qty >= 0", name="ck_transfer_item_non_neg_disp"),
        sa.CheckConstraint("received_qty >= 0", name="ck_transfer_item_non_neg_recv"),
        sa.CheckConstraint("requested_qty > 0 OR dispatched_qty > 0", name="ck_transfer_item_positive_qty"),
        sa.ForeignKeyConstraint(["item_id"], ["items.id"]),
        sa.ForeignKeyConstraint(["source_batch_id"], ["stock_batches.id"]),
        sa.ForeignKeyConstraint(["transfer_id"], ["stock_transfers.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_stock_transfer_items_id", "stock_transfer_items", ["id"])
    op.create_index("ix_stock_transfer_items_transfer_id", "stock_transfer_items", ["transfer_id"])
    op.create_index("ix_stock_transfer_items_item_id", "stock_transfer_items", ["item_id"])
    op.create_index("ix_stock_transfer_items_source_batch_id", "stock_transfer_items", ["source_batch_id"])


def downgrade() -> None:
    op.drop_table("stock_transfer_items")
    op.drop_table("stock_transfers")
    sa.Enum(name="transfer_status").drop(op.get_bind(), checkfirst=True)

    op.drop_index("ix_goods_receipts_store_id", table_name="goods_receipts")
    op.drop_constraint("fk_goods_receipts_store_id", "goods_receipts", type_="foreignkey")
    op.drop_column("goods_receipts", "store_id")

    op.drop_index("ix_stock_events_store_id", table_name="stock_events")
    op.drop_constraint("fk_stock_events_store_id", "stock_events", type_="foreignkey")
    op.drop_column("stock_events", "store_id")

    op.drop_constraint("uq_store_item_batch_number", "stock_batches", type_="unique")
    op.create_unique_constraint("uq_item_batch_number", "stock_batches", ["item_id", "batch_number"])
    op.drop_index("ix_stock_batches_store_id", table_name="stock_batches")
    op.drop_constraint("fk_stock_batches_store_id", "stock_batches", type_="foreignkey")
    op.drop_column("stock_batches", "store_id")

    op.drop_table("stores")
    sa.Enum(name="store_type").drop(op.get_bind(), checkfirst=True)
