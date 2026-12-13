import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, UploadFile, status

from app.core.db import SessionDep
from app.core.pagination import PaginationDep
from app.core.schemas import Page
from app.domains.auth.deps import SuperUser
from app.domains.items.schemas import ItemCreate, ItemRead, ItemUpdate
from app.domains.items.service import ItemService

items_router = APIRouter(prefix="/items", tags=["items"])


def get_item_service(session: SessionDep) -> ItemService:
    return ItemService(session)


ItemServiceDep = Annotated[ItemService, Depends(get_item_service)]


@items_router.get("", response_model=Page[ItemRead])
async def list_items(
    page: PaginationDep,
    service: ItemServiceDep,
    search: Annotated[str | None, Query(max_length=100)] = None,
) -> Page[ItemRead]:
    return await service.list_items(page.limit, page.offset, search)


@items_router.get("/{item_id}", response_model=ItemRead)
async def get_item(item_id: uuid.UUID, service: ItemServiceDep) -> ItemRead:
    return service.to_read(await service.get_item(item_id))


@items_router.post("", response_model=ItemRead, status_code=status.HTTP_201_CREATED)
async def create_item(data: ItemCreate, _: SuperUser, service: ItemServiceDep) -> ItemRead:
    return service.to_read(await service.create_item(data))


@items_router.patch("/{item_id}", response_model=ItemRead)
async def update_item(
    item_id: uuid.UUID, data: ItemUpdate, _: SuperUser, service: ItemServiceDep
) -> ItemRead:
    return service.to_read(await service.update_item(item_id, data))


@items_router.delete("/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_item(item_id: uuid.UUID, _: SuperUser, service: ItemServiceDep) -> None:
    await service.delete_item(item_id)


@items_router.put("/{item_id}/image", response_model=ItemRead)
async def upload_item_image(
    item_id: uuid.UUID, image: UploadFile, _: SuperUser, service: ItemServiceDep
) -> ItemRead:
    item = await service.set_image(item_id, image.file, image.content_type, image.size)
    return service.to_read(item)
