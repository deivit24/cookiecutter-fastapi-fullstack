import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.domains.orders.models import OrderStatus


class OrderLineCreate(BaseModel):
    item_id: uuid.UUID
    quantity: int = Field(ge=1, le=100)


class OrderCreate(BaseModel):
    lines: list[OrderLineCreate] = Field(min_length=1, max_length=50)


class OrderLineRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    item_id: uuid.UUID | None
    item_name: str
    unit_price: Decimal
    quantity: int


class OrderRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    status: OrderStatus
    total: Decimal
    lines: list[OrderLineRead]
    created_at: datetime


class OrderStatusUpdate(BaseModel):
    status: OrderStatus
