from decimal import Decimal

from pydantic import BaseModel

from app.schemas.invoice import InvoiceSummaryResponse


class DashboardMetricsResponse(BaseModel):
    """Operational summary metrics for the pharmacy dashboard."""

    today_sales_total: Decimal
    today_refunds_total: Decimal = Decimal("0.00")
    today_net_sales_total: Decimal = Decimal("0.00")
    today_invoice_count: int
    total_items: int
    total_stock_units: int
    pharmacy_stock_units: int = 0
    warehouse_stock_units: int = 0
    requested_transfers_count: int = 0
    in_transit_transfers_count: int = 0
    low_stock_count: int
    expiring_soon_count: int
    expired_batch_count: int
    recent_invoices: list[InvoiceSummaryResponse]
