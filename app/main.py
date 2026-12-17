from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api import (
    auth,
    goods_receipts,
    invoices,
    items,
    purchase_orders,
    reports,
    requisitions,
    stock,
    stores,
    transfers,
    users,
    vendors,
)
from app.core.config import settings
from app.core.database import get_db

app = FastAPI(title=settings.APP_NAME)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(users.router)
app.include_router(items.router)
app.include_router(stock.router)
app.include_router(invoices.router)
app.include_router(vendors.router)
app.include_router(requisitions.router)
app.include_router(purchase_orders.router)
app.include_router(goods_receipts.router)
app.include_router(stores.router)
app.include_router(transfers.router)
app.include_router(reports.router)


@app.get("/api/health", tags=["Health"])
def health_check(db: Session = Depends(get_db)) -> dict[str, str]:
    """Verify API server and PostgreSQL connection are healthy."""
    db.execute(text("SELECT 1"))
    return {"status": "ok", "database": "connected"}
