import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.core.db import SessionDep
from app.core.pagination import PaginationDep
from app.core.schemas import Page
from app.domains.auth.deps import CurrentUser, SuperUser
from app.domains.orders.schemas import OrderCreate, OrderRead, OrderStatusUpdate
from app.domains.orders.service import OrderService

orders_router = APIRouter(prefix="/orders", tags=["orders"])


def get_order_service(session: SessionDep) -> OrderService:
    return OrderService(session)


OrderServiceDep = Annotated[OrderService, Depends(get_order_service)]


@orders_router.post("", response_model=OrderRead, status_code=status.HTTP_201_CREATED)
async def create_order(data: OrderCreate, user: CurrentUser, service: OrderServiceDep) -> OrderRead:
    return OrderRead.model_validate(await service.create_order(user, data))


@orders_router.get("", response_model=Page[OrderRead])
async def list_orders(
    user: CurrentUser, page: PaginationDep, service: OrderServiceDep, all_users: bool = False
) -> Page[OrderRead]:
    """Your orders. Superusers may pass `all_users=true` to see everyone's."""
    return await service.list_orders(user, page.limit, page.offset, all_users)


@orders_router.get("/{order_id}", response_model=OrderRead)
async def get_order(order_id: uuid.UUID, user: CurrentUser, service: OrderServiceDep) -> OrderRead:
    return OrderRead.model_validate(await service.get_order(user, order_id))


@orders_router.post("/{order_id}/cancel", response_model=OrderRead)
async def cancel_order(
    order_id: uuid.UUID, user: CurrentUser, service: OrderServiceDep
) -> OrderRead:
    return OrderRead.model_validate(await service.cancel_order(user, order_id))


@orders_router.patch("/{order_id}/status", response_model=OrderRead)
async def update_order_status(
    order_id: uuid.UUID, data: OrderStatusUpdate, user: SuperUser, service: OrderServiceDep
) -> OrderRead:
    return OrderRead.model_validate(await service.update_status(user, order_id, data.status))
