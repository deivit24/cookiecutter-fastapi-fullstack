from decimal import Decimal

from sqlmodel import Field

from app.core.models import Timestamps, UUIDPrimaryKey


class Item(UUIDPrimaryKey, Timestamps, table=True):
    __tablename__ = "items"

    name: str = Field(max_length=255, index=True)
    description: str | None = None
    price: Decimal = Field(max_digits=10, decimal_places=2)
    stock: int = 0
    image_key: str | None = Field(default=None, max_length=512)
