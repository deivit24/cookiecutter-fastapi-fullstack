"""Business logic. Services own transactions (commit) and dispatch tasks."""

import asyncio
import dataclasses
import logging
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import anyio
from sqlalchemy.exc import IntegrityError
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core import llm
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.exceptions import (
    AppError,
    BadGateway,
    BadRequest,
    Conflict,
    NotFound,
    PayloadTooLarge,
    PermissionDenied,
    ServiceUnavailable,
    TooManyRequests,
    Unauthorized,
)
from app.core.llm import ChatMessage
from app.core.models import utcnow
from app.core.redis import redis_client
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
from app.core.sse import sse_event
from app.models import Conversation, Message, MessageRole, MessageStatus, RefreshToken, User
from app.repositories import (
    ConversationRepository,
    MessageRepository,
    RefreshTokenRepository,
    UserRepository,
)
from app.schemas import (
    ConversationCreate,
    ConversationDetail,
    ConversationRead,
    ConversationUpdate,
    LLMCheck,
    LLMHealth,
    MessageCreate,
    MessageRead,
    ModelList,
    PasswordChange,
    TokenPair,
    UserAdminUpdate,
    UserCreate,
    UserRead,
    UserUpdateMe,
)
from app.tasks import generate_title, send_password_reset_email, send_verification_email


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


BASE_SYSTEM_PROMPT = (
    "You are a helpful assistant. Answer clearly and concisely, and use Markdown when it helps."
)


@dataclass(frozen=True)
class Prompt:
    messages: list[ChatMessage]
    prompt_tokens: int  # as counted for the budget (the provider's count may differ slightly)
    dropped: int  # older history messages that did not fit


def input_budget(model: str) -> int:
    """Tokens the prompt may use: the context window minus room for the answer."""
    window = llm.context_window(model)
    return max(window - settings.LLM_RESPONSE_TOKENS, window // 2)


def build_prompt(
    *,
    question: str,
    history: list[ChatMessage],
    model: str,
    system_prompt: str | None = None,
) -> Prompt:
    """System prompt, as much recent history as fits (oldest first), then the question.

    `history` is oldest first. It is filled newest first, so the oldest turns are dropped.
    """
    system: ChatMessage = {
        "role": "system",
        "content": "\n\n".join(p for p in (BASE_SYSTEM_PROMPT, system_prompt) if p),
    }
    user: ChatMessage = {"role": "user", "content": question}
    budget = input_budget(model)
    used = llm.count_tokens([system, user], model=model)
    if used > budget:
        raise PayloadTooLarge("The message is too long for the model's context")
    kept: list[ChatMessage] = []
    for message in reversed(history):
        tokens = llm.count_tokens([message], model=model)
        if used + tokens > budget:
            break
        kept.append(message)
        used += tokens
    kept.reverse()
    # Some providers require the first turn after the system prompt to be the user's.
    while kept and kept[0]["role"] != "user":
        used -= llm.count_tokens([kept.pop(0)], model=model)
    return Prompt(
        messages=[system, *kept, user], prompt_tokens=used, dropped=len(history) - len(kept)
    )


def check_model(model: str) -> str:
    """Refuse models outside LLM_ALLOWED_MODELS (when set). The proxy validates the rest."""
    allowed = settings.LLM_ALLOWED_MODELS
    if allowed and model not in allowed:
        raise BadRequest(f"Model '{model}' is not available")
    return model


class ConversationService:
    """Conversations belong to one user: anyone else gets a 404, as if they didn't exist."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.conversations = ConversationRepository(session)
        self.messages = MessageRepository(session)

    async def get(self, user: User, conversation_id: uuid.UUID) -> Conversation:
        conversation = await self.conversations.get_for_user(conversation_id, user.id)
        if conversation is None:
            raise NotFound("Conversation not found")
        return conversation

    async def list_page(
        self, user: User, *, archived: bool, query: str | None, limit: int, offset: int
    ) -> Page[ConversationRead]:
        rows, total = await self.conversations.list_page(
            user.id, archived=archived, query=query, limit=limit, offset=offset
        )
        items = [ConversationRead.model_validate(c) for c in rows]
        return Page(items=items, total=total, limit=limit, offset=offset)

    async def create(self, user: User, data: ConversationCreate) -> Conversation:
        conversation = self.conversations.add(
            Conversation(
                user_id=user.id,
                model=check_model(data.model or settings.LLM_CHAT_MODEL),
                system_prompt=data.system_prompt,
                temperature=data.temperature,
            )
        )
        await self.session.commit()
        return conversation

    async def detail(self, user: User, conversation_id: uuid.UUID) -> ConversationDetail:
        conversation = await self.get(user, conversation_id)
        messages = await self.messages.list_for_conversation(conversation.id)
        return ConversationDetail(
            **ConversationRead.model_validate(conversation).model_dump(),
            messages=[MessageRead.model_validate(m) for m in messages],
        )

    async def update(
        self, user: User, conversation_id: uuid.UUID, data: ConversationUpdate
    ) -> Conversation:
        conversation = await self.get(user, conversation_id)
        changes = data.model_dump(exclude_unset=True)
        if "archived" in changes:
            archived = changes.pop("archived")
            if archived and conversation.archived_at is None:
                conversation.archived_at = utcnow()
            elif archived is False:
                conversation.archived_at = None
        if changes.get("model") is not None:
            check_model(changes["model"])
        for name in ("model", "pinned"):  # not nullable: null means "leave as is"
            if name in changes and changes[name] is None:
                del changes[name]
        if "title" in changes and changes["title"] is not None:
            changes["title"] = changes["title"].strip() or None
        for name, value in changes.items():
            setattr(conversation, name, value)
        await self.session.commit()
        return conversation

    async def delete(self, user: User, conversation_id: uuid.UUID) -> None:
        conversation = await self.get(user, conversation_id)
        await self.conversations.delete(conversation)
        await self.session.commit()


logger = logging.getLogger(__name__)

HISTORY_LIMIT = 200  # most recent messages read for the prompt; the token budget trims further
STOP_CHECK_EVERY = 5  # chunks between checks for a stop request or a gone client
STOP_KEY_SECONDS = 600

# The `code` of an `error` event, so the client can react without parsing messages.
ERROR_CODES: tuple[tuple[type[AppError], str], ...] = (
    (PayloadTooLarge, "context_window"),
    (TooManyRequests, "rate_limited"),
    (BadRequest, "bad_request"),
    (ServiceUnavailable, "unavailable"),
    (BadGateway, "provider_error"),
)

type DisconnectCheck = Callable[[], Awaitable[bool]]


def stop_key(message_id: uuid.UUID) -> str:
    """Redis key that asks the stream writing `message_id` to stop (works across replicas)."""
    return f"stop:{message_id}"


def error_code(exc: AppError) -> str:
    return next((code for kind, code in ERROR_CODES if isinstance(exc, kind)), "provider_error")


class ChatService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.conversations = ConversationService(session)
        self.messages = MessageRepository(session)

    async def start(
        self, user: User, conversation_id: uuid.UUID, data: MessageCreate
    ) -> "ChatStream":
        """Commit the question and an empty `streaming` reply, and return the stream to run.

        Everything that can fail cleanly (404, unknown model, too long) fails here, as a normal
        HTTP error, before any event is sent. The stream itself never uses this session.
        """
        conversation = await self.conversations.get(user, conversation_id)
        model = check_model(data.model) if data.model else conversation.model
        recent = await self.messages.recent_history(conversation.id, HISTORY_LIMIT)
        prompt = build_prompt(
            question=data.content,
            history=[{"role": m.role, "content": m.content} for m in reversed(recent)],
            model=model,
            system_prompt=conversation.system_prompt,
        )
        if prompt.dropped:
            logger.info(
                "Conversation %s: %s older messages left out of the prompt",
                conversation.id,
                prompt.dropped,
            )
        now = utcnow()
        question = self.messages.add(
            Message(
                conversation_id=conversation.id,
                role=MessageRole.USER,
                content=data.content,
                created_at=now,
            )
        )
        reply = self.messages.add(
            Message(
                conversation_id=conversation.id,
                role=MessageRole.ASSISTANT,
                status=MessageStatus.STREAMING,
                model=model,
                # Strictly after the question, so ordering by created_at never swaps them.
                created_at=now + timedelta(microseconds=1),
            )
        )
        conversation.model = model  # the picker's choice sticks for the next message
        conversation.last_message_at = now
        await self.session.commit()
        params: dict[str, Any] = {}
        if conversation.temperature is not None:
            params["temperature"] = conversation.temperature
        return ChatStream(
            conversation_id=conversation.id,
            user_message_id=question.id,
            assistant_message_id=reply.id,
            user_id=str(user.id),
            model=model,
            prompt=prompt,
            params=params,
            needs_title=conversation.title is None,
        )

    async def request_stop(
        self, user: User, conversation_id: uuid.UUID, message_id: uuid.UUID
    ) -> None:
        conversation = await self.conversations.get(user, conversation_id)
        message = await self.messages.get_in_conversation(conversation.id, message_id)
        if message is None:
            raise NotFound("Message not found")
        if message.status == MessageStatus.STREAMING:
            await redis_client.set(stop_key(message.id), "1", ex=STOP_KEY_SECONDS)


@dataclass
class _Reply:
    """What a stream has produced so far. Anything that doesn't finish counts as cancelled."""

    parts: list[str] = dataclasses.field(default_factory=list)
    status: MessageStatus = MessageStatus.CANCELLED
    usage: llm.Usage | None = None
    error: str | None = None
    error_code: str | None = None
    started: float = dataclasses.field(default_factory=time.perf_counter)

    @property
    def content(self) -> str:
        return "".join(self.parts)

    def fail(self, code: str, message: str) -> None:
        self.status, self.error_code, self.error = MessageStatus.ERROR, code, message


@dataclass(frozen=True)
class ChatStream:
    """One assistant reply, streamed as server-sent events and saved when it ends."""

    conversation_id: uuid.UUID
    user_message_id: uuid.UUID
    assistant_message_id: uuid.UUID
    user_id: str
    model: str
    prompt: Prompt
    params: dict[str, Any]
    needs_title: bool

    async def events(self, is_disconnected: DisconnectCheck) -> AsyncGenerator[str]:
        """message.created, delta*, then usage + done, or error.

        The reply is saved in `finally`, so a stop, a provider error, a disconnect (the stream
        is cancelled or closed) and a normal finish all leave the message in a final state.
        """
        yield sse_event(
            "message.created",
            {
                "user_message_id": self.user_message_id,
                "assistant_message_id": self.assistant_message_id,
            },
        )
        reply = _Reply()
        try:
            async with aclosing(self._generate(reply, is_disconnected)) as texts:
                async for text in texts:
                    yield sse_event("delta", {"text": text})
        except AppError as exc:
            reply.fail(error_code(exc), exc.detail)
        except Exception:
            logger.exception("Chat stream for message %s failed", self.assistant_message_id)
            reply.fail("internal", "Something went wrong while writing the reply")
        finally:
            with anyio.CancelScope(shield=True):
                usage = await self._save(reply)
        if reply.status == MessageStatus.ERROR:
            yield sse_event("error", {"message": reply.error, "code": reply.error_code})
            return
        yield sse_event(
            "usage",
            {
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "cost_usd": usage.cost_usd,
            },
        )
        yield sse_event("done", {"status": reply.status})

    async def _generate(
        self, reply: _Reply, is_disconnected: DisconnectCheck
    ) -> AsyncGenerator[str]:
        chunks = llm.stream_chat(
            self.prompt.messages, model=self.model, user_id=self.user_id, **self.params
        )
        async with aclosing(chunks):  # stopping early must close the provider's HTTP stream
            index = 0
            async for chunk in chunks:
                if usage := llm.chunk_usage(chunk, model=self.model):
                    reply.usage = usage
                if text := llm.chunk_text(chunk):
                    reply.parts.append(text)
                    yield text
                index += 1
                if index % STOP_CHECK_EVERY == 0 and await self._should_stop(is_disconnected):
                    return  # reply.status stays CANCELLED
        reply.status = MessageStatus.COMPLETE

    async def _should_stop(self, is_disconnected: DisconnectCheck) -> bool:
        if await is_disconnected():
            return True
        return bool(await redis_client.exists(stop_key(self.assistant_message_id)))

    def _final_usage(self, reply: _Reply) -> llm.Usage:
        """The provider's usage, or an estimate when it sent none (e.g. the stream was cut)."""
        if reply.usage is not None:
            return reply.usage
        content = reply.content
        completion_tokens = (
            llm.count_tokens([{"role": "assistant", "content": content}], model=self.model)
            if content
            else 0
        )
        prompt_tokens = self.prompt.prompt_tokens
        cost = llm.token_cost(prompt_tokens, completion_tokens, model=self.model)
        return llm.Usage(prompt_tokens, completion_tokens, cost)

    async def _save(self, reply: _Reply) -> llm.Usage:
        """Write the final reply in a short session of its own, then queue the title."""
        usage = self._final_usage(reply)
        try:
            async with SessionLocal() as session:
                message = await MessageRepository(session).get(self.assistant_message_id)
                if message is not None:  # None: the conversation was deleted meanwhile
                    message.content = reply.content
                    message.status = reply.status
                    message.error = reply.error
                    message.prompt_tokens = usage.prompt_tokens
                    message.completion_tokens = usage.completion_tokens
                    message.cost_usd = (
                        None if usage.cost_usd is None else Decimal(str(round(usage.cost_usd, 6)))
                    )
                    message.latency_ms = round((time.perf_counter() - reply.started) * 1000)
                    await session.commit()
            await redis_client.delete(stop_key(self.assistant_message_id))
        except Exception:
            # Left `streaming`: the chat.purge_orphan_streams job marks it failed later.
            logger.exception("Could not save message %s", self.assistant_message_id)
            return usage
        if reply.status == MessageStatus.COMPLETE and self.needs_title:
            try:
                generate_title.delay(str(self.conversation_id))
            except Exception:  # a missing title must never break a chat
                logger.exception("Could not queue a title for %s", self.conversation_id)
        return usage
