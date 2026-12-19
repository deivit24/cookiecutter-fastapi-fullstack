"""Business logic. Services own transactions (commit) and dispatch tasks."""

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core import llm
from app.core.config import settings
from app.core.exceptions import (
    AppError,
    BadRequest,
    Conflict,
    NotFound,
    PermissionDenied,
    Unauthorized,
)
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
from app.models import RefreshToken, User
from app.repositories import RefreshTokenRepository, UserRepository
from app.schemas import (
    LLMCheck,
    LLMHealth,
    ModelList,
    PasswordChange,
    TokenPair,
    UserAdminUpdate,
    UserCreate,
    UserRead,
    UserUpdateMe,
)
from app.tasks import send_password_reset_email, send_verification_email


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


class LLMService:
    """The model catalogue and a live health check of the configured LLM endpoint."""

    async def list_models(self) -> ModelList:
        return ModelList(default=settings.LLM_CHAT_MODEL, models=await llm.list_models())

    async def health(self) -> LLMHealth:
        chat, embedding = await asyncio.gather(
            _timed(settings.LLM_CHAT_MODEL, _check_chat),
            _timed(settings.LLM_EMBEDDING_MODEL, _check_embedding),
        )
        return LLMHealth(
            status="ok" if chat.ok and embedding.ok else "error",
            mode="proxy" if settings.LLM_API_BASE else "direct",
            chat=chat,
            embedding=embedding,
        )


async def _check_chat() -> str | None:
    await llm.complete([{"role": "user", "content": "Reply with: ok"}], max_tokens=1)
    return None


async def _check_embedding() -> str | None:
    [vector] = await llm.embed(["ping"])
    if len(vector) != settings.EMBEDDING_DIMENSIONS:
        return (
            f"The model returns {len(vector)} dimensions but EMBEDDING_DIMENSIONS is "
            f"{settings.EMBEDDING_DIMENSIONS}"
        )
    return None


async def _timed(model: str, check: Callable[[], Awaitable[str | None]]) -> LLMCheck:
    """Run one check; an AppError or a returned message marks it failed."""
    started = time.perf_counter()
    try:
        error = await check()
    except AppError as exc:
        error = exc.detail
    latency_ms = round((time.perf_counter() - started) * 1000)
    return LLMCheck(ok=error is None, model=model, latency_ms=latency_ms, error=error)
