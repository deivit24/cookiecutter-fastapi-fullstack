import mimetypes
import uuid
from typing import IO

from sqlmodel.ext.asyncio.session import AsyncSession

from app.core import storage
from app.core.exceptions import BadRequest, NotFound
from app.core.schemas import Page
from app.domains.items.models import Item
from app.domains.items.repository import ItemRepository
from app.domains.items.schemas import ItemCreate, ItemRead, ItemUpdate

ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024


class ItemService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.items = ItemRepository(session)

    @staticmethod
    def to_read(item: Item) -> ItemRead:
        image_url = storage.presigned_url(item.image_key) if item.image_key else None
        return ItemRead(**item.model_dump(exclude={"image_key"}), image_url=image_url)

    async def list_items(self, limit: int, offset: int, search: str | None) -> Page[ItemRead]:
        items, total = await self.items.list_page(limit, offset, search)
        return Page(items=[self.to_read(i) for i in items], total=total, limit=limit, offset=offset)

    async def get_item(self, item_id: uuid.UUID) -> Item:
        item = await self.items.get(item_id)
        if item is None:
            raise NotFound("Item not found")
        return item

    async def create_item(self, data: ItemCreate) -> Item:
        item = self.items.add(Item(**data.model_dump()))
        await self.session.commit()
        return item

    async def update_item(self, item_id: uuid.UUID, data: ItemUpdate) -> Item:
        item = await self.get_item(item_id)
        for field, value in data.model_dump(exclude_unset=True).items():
            setattr(item, field, value)
        await self.session.commit()
        return item

    async def delete_item(self, item_id: uuid.UUID) -> None:
        item = await self.get_item(item_id)
        image_key = item.image_key
        await self.items.delete(item)
        await self.session.commit()
        if image_key:
            await storage.delete(image_key)

    async def set_image(
        self, item_id: uuid.UUID, fileobj: IO[bytes], content_type: str | None, size: int | None
    ) -> Item:
        if content_type not in ALLOWED_IMAGE_TYPES:
            raise BadRequest(f"Image must be one of: {', '.join(sorted(ALLOWED_IMAGE_TYPES))}")
        if size is None or size > MAX_IMAGE_BYTES:
            raise BadRequest(f"Image must be smaller than {MAX_IMAGE_BYTES // 1024 // 1024} MB")
        item = await self.get_item(item_id)
        extension = mimetypes.guess_extension(content_type) or ""
        key = f"items/{item.id}/{uuid.uuid4().hex}{extension}"
        await storage.upload(key, fileobj, content_type)
        old_key, item.image_key = item.image_key, key
        await self.session.commit()
        if old_key:
            await storage.delete(old_key)
        return item
