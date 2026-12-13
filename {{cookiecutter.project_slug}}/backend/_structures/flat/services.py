"""Business logic. Services own transactions (commit) and dispatch tasks."""

import mimetypes
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import IO

from sqlalchemy.exc import IntegrityError
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core import storage
from app.core.config import settings
from app.core.exceptions import BadRequest, Conflict, NotFound, PermissionDenied, Unauthorized
from app.core.schemas import Page
from app.core.security import (
    create_access_token,
    create_reset_token,
    create_token,
    create_verify_token,
    decode_token,
    hash_password,
    password_fingerprint,
    verify_password,
)
from app.models import Item, Order, OrderLine, OrderStatus, RefreshToken, User
from app.repositories import ItemRepository, OrderRepository, RefreshTokenRepository, UserRepository
from app.schemas import (
    ItemCreate,
    ItemRead,
    ItemUpdate,
    OrderCreate,
    OrderRead,
    PasswordChange,
    TokenPair,
    UserAdminUpdate,
    UserCreate,
    UserRead,
    UserUpdateMe,
)
from app.tasks import send_order_confirmation, send_password_reset_email, send_verification_email


class AuthService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.users = UserRepository(session)
        self.refresh_tokens = RefreshTokenRepository(session)

    # Registration & verification -------------------------------------------------

    async def register(self, data: UserCreate) -> User:
        if await self.users.get_by_username(data.username):
            raise Conflict("Username is already taken")
        if await self.users.get_by_email(data.email):
            raise Conflict("Email is already registered")
        user = self.users.add(
            User(
                username=data.username,
                email=data.email,
                full_name=data.full_name,
                hashed_password=hash_password(data.password),
                is_verified=not settings.REQUIRE_EMAIL_VERIFICATION,
            )
        )
        try:
            await self.session.commit()
        except IntegrityError as exc:  # lost a race with a concurrent signup
            await self.session.rollback()
            raise Conflict("Username or email is already registered") from exc
        if not user.is_verified:
            self._send_verification(user)
        return user

    async def verify_email(self, token: str) -> User:
        payload = decode_token(token, "verify")
        user = await self.users.get(uuid.UUID(payload["sub"])) if payload else None
        if user is None:
            raise BadRequest("Invalid or expired verification link")
        if not user.is_verified:
            user.is_verified = True
            await self.session.commit()
        return user

    async def resend_verification(self, email: str) -> None:
        user = await self.users.get_by_email(email)
        if user and user.is_active and not user.is_verified:
            self._send_verification(user)

    def _send_verification(self, user: User) -> None:
        send_verification_email.delay(user.email, user.username, create_verify_token(user.id))

    # Login & tokens ----------------------------------------------------------------

    async def login(self, login: str, password: str) -> TokenPair:
        user = await self.users.get_by_login(login)
        if not verify_password(password, user.hashed_password if user else None) or user is None:
            raise Unauthorized("Incorrect username or password")
        if not user.is_active:
            raise PermissionDenied("This account is disabled")
        if settings.REQUIRE_EMAIL_VERIFICATION and not user.is_verified:
            raise PermissionDenied("Please verify your email address first")
        return await self._issue_tokens(user)

    async def refresh(self, refresh_token: str) -> TokenPair:
        payload = decode_token(refresh_token, "refresh")
        stored = await self.refresh_tokens.get(payload["jti"]) if payload else None
        if stored is None:
            raise Unauthorized("Invalid refresh token")
        if stored.revoked_at is not None:
            # A rotated token was used again: assume it was stolen, log out everywhere.
            await self.refresh_tokens.revoke_all_for_user(stored.user_id)
            await self.session.commit()
            raise Unauthorized("Refresh token reuse detected")
        user = await self.users.get(stored.user_id)
        if user is None or not user.is_active:
            raise Unauthorized("Invalid refresh token")
        stored.revoked_at = datetime.now(UTC)
        return await self._issue_tokens(user)

    async def logout(self, refresh_token: str) -> None:
        payload = decode_token(refresh_token, "refresh")
        stored = await self.refresh_tokens.get(payload["jti"]) if payload else None
        if stored is not None and stored.revoked_at is None:
            stored.revoked_at = datetime.now(UTC)
            await self.session.commit()

    async def _issue_tokens(self, user: User) -> TokenPair:
        refresh, jti, expires_at = create_token(
            user.id, "refresh", timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
        )
        self.refresh_tokens.add(RefreshToken(jti=jti, user_id=user.id, expires_at=expires_at))
        await self.session.commit()
        return TokenPair(access_token=create_access_token(user.id), refresh_token=refresh)

    # Password reset ----------------------------------------------------------------

    async def forgot_password(self, email: str) -> None:
        # Same response whether or not the account exists (no user enumeration).
        user = await self.users.get_by_email(email)
        if user and user.is_active:
            token = create_reset_token(user.id, user.hashed_password)
            send_password_reset_email.delay(user.email, user.username, token)

    async def reset_password(self, token: str, new_password: str) -> None:
        payload = decode_token(token, "reset")
        user = await self.users.get(uuid.UUID(payload["sub"])) if payload else None
        if (
            payload is None
            or user is None
            or payload.get("pwd") != password_fingerprint(user.hashed_password)
        ):
            raise BadRequest("Invalid or expired reset link")
        user.hashed_password = hash_password(new_password)
        user.is_verified = True  # they proved they own the inbox
        await self.refresh_tokens.revoke_all_for_user(user.id)
        await self.session.commit()


class UserService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.users = UserRepository(session)

    async def update_me(self, user: User, data: UserUpdateMe) -> User:
        for field, value in data.model_dump(exclude_unset=True).items():
            setattr(user, field, value)
        await self.session.commit()
        return user

    async def change_password(self, user: User, data: PasswordChange) -> None:
        if not verify_password(data.current_password, user.hashed_password):
            raise BadRequest("Current password is incorrect")
        user.hashed_password = hash_password(data.new_password)
        await RefreshTokenRepository(self.session).revoke_all_for_user(user.id)
        await self.session.commit()

    async def list_users(self, limit: int, offset: int) -> Page[UserRead]:
        users, total = await self.users.list_page(limit, offset)
        items = [UserRead.model_validate(u) for u in users]
        return Page(items=items, total=total, limit=limit, offset=offset)

    async def get_user(self, user_id: uuid.UUID) -> User:
        user = await self.users.get(user_id)
        if user is None:
            raise NotFound("User not found")
        return user

    async def admin_update(self, user_id: uuid.UUID, data: UserAdminUpdate) -> User:
        user = await self.get_user(user_id)
        for field, value in data.model_dump(exclude_unset=True).items():
            setattr(user, field, value)
        await self.session.commit()
        return user

    async def create_superuser(self, username: str, email: str, password: str) -> tuple[User, bool]:
        """Create a superuser, or promote + reset the password of an existing user."""
        user = await self.users.get_by_username(username) or await self.users.get_by_email(email)
        created = user is None
        if user is None:
            user = self.users.add(
                User(username=username.lower(), email=email.lower(), hashed_password="")
            )
        user.hashed_password = hash_password(password)
        user.is_superuser = True
        user.is_verified = True
        user.is_active = True
        await self.session.commit()
        return user, created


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


# Which status changes are allowed, and from where.
TRANSITIONS: dict[OrderStatus, set[OrderStatus]] = {
    OrderStatus.PENDING: {OrderStatus.PAID, OrderStatus.CANCELLED},
    OrderStatus.PAID: {OrderStatus.SHIPPED, OrderStatus.CANCELLED},
    OrderStatus.SHIPPED: set(),
    OrderStatus.CANCELLED: set(),
}


class OrderService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.orders = OrderRepository(session)
        self.items = ItemRepository(session)

    async def create_order(self, user: User, data: OrderCreate) -> Order:
        quantities: Counter[uuid.UUID] = Counter()
        for line in data.lines:
            quantities[line.item_id] += line.quantity

        items = await self.items.get_many_for_update(list(quantities))
        order = Order(user_id=user.id)
        total = Decimal("0")
        for item_id, quantity in quantities.items():
            item = items.get(item_id)
            if item is None:
                raise NotFound(f"Item {item_id} not found")
            if item.stock < quantity:
                raise Conflict(f"Not enough stock for '{item.name}' ({item.stock} left)")
            item.stock -= quantity
            total += item.price * quantity
            order.lines.append(
                OrderLine(
                    item_id=item.id, item_name=item.name, unit_price=item.price, quantity=quantity
                )
            )
        order.total = total
        self.orders.add(order)
        await self.session.commit()

        send_order_confirmation.delay(
            user.email,
            user.username,
            str(order.id),
            str(order.total),
            [f"{line.quantity} x {line.item_name} @ {line.unit_price}" for line in order.lines],
        )
        return order

    async def list_orders(
        self, user: User, limit: int, offset: int, all_users: bool
    ) -> Page[OrderRead]:
        owner = None if (all_users and user.is_superuser) else user.id
        orders, total = await self.orders.list_page(limit, offset, user_id=owner)
        items = [OrderRead.model_validate(o) for o in orders]
        return Page(items=items, total=total, limit=limit, offset=offset)

    async def get_order(
        self, user: User, order_id: uuid.UUID, *, for_update: bool = False
    ) -> Order:
        order = await self.orders.get(order_id, for_update=for_update)
        # 404 (not 403) for other people's orders: don't reveal that they exist.
        if order is None or (order.user_id != user.id and not user.is_superuser):
            raise NotFound("Order not found")
        return order

    async def cancel_order(self, user: User, order_id: uuid.UUID) -> Order:
        order = await self.get_order(user, order_id, for_update=True)
        if order.status != OrderStatus.PENDING:
            raise BadRequest("Only pending orders can be cancelled")
        return await self._set_status(order, OrderStatus.CANCELLED)

    async def update_status(self, user: User, order_id: uuid.UUID, status: OrderStatus) -> Order:
        order = await self.get_order(user, order_id, for_update=True)
        return await self._set_status(order, status)

    async def _set_status(self, order: Order, status: OrderStatus) -> Order:
        if status not in TRANSITIONS[OrderStatus(order.status)]:
            raise BadRequest(f"Cannot change order from '{order.status}' to '{status}'")
        if status == OrderStatus.CANCELLED:
            await self._restock(order)
        order.status = status
        await self.session.commit()
        return order

    async def _restock(self, order: Order) -> None:
        ids = [line.item_id for line in order.lines if line.item_id is not None]
        items = await self.items.get_many_for_update(ids)
        for line in order.lines:
            if line.item_id in items:
                items[line.item_id].stock += line.quantity
