"""Menu schemas."""

from __future__ import annotations

from pydantic import BaseModel


class MenuItemResponse(BaseModel):
    id: int
    name: str
    category: str
    price_paise: int
    stock_available: int
    is_available: bool
    cook_to_order: bool
