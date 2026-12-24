"""What a price check needs."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class PriceQuery(BaseModel):
    product: str = Field(..., min_length=2, max_length=100, description="What to look for, e.g. 'USB-C cable'.")
    max_price: Optional[float] = Field(None, gt=0, description="Only report products at or under this price (₹).")
    in_stock_only: bool = Field(False, description="Only report products that are in stock.")
