"""HTTP routes. No business rules here."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, UploadFile, status
from fastapi.security import OAuth2PasswordRequestForm

from app.core.db import SessionDep
from app.core.pagination import PaginationDep
from app.core.rate_limit import RateLimit
from app.core.schemas import Message, Page
from app.deps import CurrentUser, SuperUser
from app.schemas import (
    EmailRequest,
    ItemCreate,
    ItemRead,
    ItemUpdate,
    OrderCreate,
    OrderRead,
    OrderStatusUpdate,
    PasswordChange,
    PasswordResetConfirm,
    RefreshRequest,
    TokenPair,
    TokenRequest,
    UserAdminUpdate,
    UserCreate,
    UserRead,
    UserUpdateMe,
)
from app.services import AuthService, ItemService, OrderService, UserService

auth_router = APIRouter(prefix="/auth", tags=["auth"])


def get_auth_service(session: SessionDep) -> AuthService:
    return AuthService(session)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


@auth_router.post(
    "/register",
    response_model=UserRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(RateLimit("register", limit=10, window=3600))],
)
async def register(data: UserCreate, service: AuthServiceDep) -> UserRead:
    return UserRead.model_validate(await service.register(data))


@auth_router.post(
    "/login",
    response_model=TokenPair,
    dependencies=[Depends(RateLimit("login", limit=10, window=60))],
)
async def login(
    form: Annotated[OAuth2PasswordRequestForm, Depends()], service: AuthServiceDep
) -> TokenPair:
    """OAuth2 password flow. `username` may be the username or the email address."""
    return await service.login(form.username, form.password)


@auth_router.post(
    "/refresh",
    response_model=TokenPair,
    dependencies=[Depends(RateLimit("refresh", limit=30, window=60))],
)
async def refresh(data: RefreshRequest, service: AuthServiceDep) -> TokenPair:
    return await service.refresh(data.refresh_token)


@auth_router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(data: RefreshRequest, service: AuthServiceDep) -> None:
    await service.logout(data.refresh_token)


@auth_router.post("/verify-email", response_model=UserRead)
async def verify_email(data: TokenRequest, service: AuthServiceDep) -> UserRead:
    return UserRead.model_validate(await service.verify_email(data.token))


@auth_router.post(
    "/resend-verification",
    response_model=Message,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(RateLimit("resend-verification", limit=3, window=600))],
)
async def resend_verification(data: EmailRequest, service: AuthServiceDep) -> Message:
    await service.resend_verification(data.email)
    return Message(detail="If that account needs verification, an email is on its way.")


@auth_router.post(
    "/forgot-password",
    response_model=Message,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(RateLimit("forgot-password", limit=3, window=600))],
)
async def forgot_password(data: EmailRequest, service: AuthServiceDep) -> Message:
    await service.forgot_password(data.email)
    return Message(detail="If that account exists, a reset link is on its way.")


@auth_router.post(
    "/reset-password",
    response_model=Message,
    dependencies=[Depends(RateLimit("reset-password", limit=10, window=600))],
)
async def reset_password(data: PasswordResetConfirm, service: AuthServiceDep) -> Message:
    await service.reset_password(data.token, data.new_password)
    return Message(detail="Password updated. Please log in again.")


users_router = APIRouter(prefix="/users", tags=["users"])


def get_user_service(session: SessionDep) -> UserService:
    return UserService(session)


UserServiceDep = Annotated[UserService, Depends(get_user_service)]


@users_router.get("/me", response_model=UserRead)
async def read_me(user: CurrentUser) -> UserRead:
    return UserRead.model_validate(user)


@users_router.patch("/me", response_model=UserRead)
async def update_me(data: UserUpdateMe, user: CurrentUser, service: UserServiceDep) -> UserRead:
    return UserRead.model_validate(await service.update_me(user, data))


@users_router.post("/me/password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(data: PasswordChange, user: CurrentUser, service: UserServiceDep) -> None:
    await service.change_password(user, data)


@users_router.get("", response_model=Page[UserRead])
async def list_users(_: SuperUser, page: PaginationDep, service: UserServiceDep) -> Page[UserRead]:
    return await service.list_users(page.limit, page.offset)


@users_router.get("/{user_id}", response_model=UserRead)
async def get_user(user_id: uuid.UUID, _: SuperUser, service: UserServiceDep) -> UserRead:
    return UserRead.model_validate(await service.get_user(user_id))


@users_router.patch("/{user_id}", response_model=UserRead)
async def update_user(
    user_id: uuid.UUID, data: UserAdminUpdate, _: SuperUser, service: UserServiceDep
) -> UserRead:
    return UserRead.model_validate(await service.admin_update(user_id, data))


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
