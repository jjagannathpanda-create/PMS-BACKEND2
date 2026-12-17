"""Rename Warehouse store display name and stock event notes to Indent

Revision ID: 008_rename_warehouse_to_indent
Revises: 007_stores_and_transfers
Create Date: 2026-12-17
"""
from typing import Sequence, Union

from alembic import op

revision: str = "008_rename_warehouse_to_indent"
down_revision: Union[str, None] = "007_stores_and_transfers"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE stores
        SET name = 'Indent',
            address = 'Central Medicine Indent Storage'
        WHERE code = 'WAREHOUSE' AND name = 'Warehouse'
        """
    )
    op.execute(
        """
        UPDATE stock_events
        SET notes = REPLACE(notes, 'Warehouse', 'Indent')
        WHERE notes LIKE '%Warehouse%'
        """
    )


def downgrade() -> None:
    op.execute(
        """
        UPDATE stores
        SET name = 'Warehouse',
            address = 'Central Medicine Storage Warehouse'
        WHERE code = 'WAREHOUSE' AND name = 'Indent'
        """
    )
    op.execute(
        """
        UPDATE stock_events
        SET notes = REPLACE(
            REPLACE(
                REPLACE(
                    REPLACE(notes, 'Arrived from Indent', 'Arrived from Warehouse'),
                    '-> Indent', '-> Warehouse'
                ),
                'Direct stock entry into Indent', 'Direct stock entry into Warehouse'
            ),
            'In-transit shipment recalled to Indent', 'In-transit shipment recalled to Warehouse'
        )
        WHERE notes LIKE '%Indent%'
        """
    )
