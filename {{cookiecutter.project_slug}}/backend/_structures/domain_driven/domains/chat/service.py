import dataclasses
import logging
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any

import anyio
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core import llm
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.exceptions import (
    AppError,
    BadGateway,
    BadRequest,
    NotFound,
    PayloadTooLarge,
    ServiceUnavailable,
    TooManyRequests,
)
from app.core.models import utcnow
from app.core.redis import redis_client
from app.core.schemas import Page
from app.core.sse import sse_event
from app.domains.chat.models import Conversation, Message, MessageRole, MessageStatus
from app.domains.chat.prompt import Prompt, build_prompt, join_prompts
from app.domains.chat.repository import ConversationRepository, MessageRepository
from app.domains.chat.schemas import (
    ConversationCreate,
    ConversationDetail,
    ConversationRead,
    ConversationUpdate,
    MessageCreate,
    MessageRead,
)
from app.domains.chat.tasks import generate_title
from app.domains.llm.service import check_model
from app.domains.users.models import User
from app.domains.workspaces.models import WorkspaceRole
from app.domains.workspaces.service import WorkspaceService


class ConversationService:
    """Conversations belong to one user: anyone else gets a 404, as if they didn't exist.

    A conversation in a workspace also needs its user to be a member (any role) of it.
    """

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.conversations = ConversationRepository(session)
        self.messages = MessageRepository(session)
        self.workspaces = WorkspaceService(session)

    async def get(self, user: User, conversation_id: uuid.UUID) -> Conversation:
        conversation = await self.conversations.get_for_user(conversation_id, user.id)
        if conversation is None:
            raise NotFound("Conversation not found")
        return conversation

    async def list_page(
        self,
        user: User,
        *,
        archived: bool,
        query: str | None,
        workspace_id: uuid.UUID | None = None,
        limit: int,
        offset: int,
    ) -> Page[ConversationRead]:
        rows, total = await self.conversations.list_page(
            user.id,
            archived=archived,
            query=query,
            workspace_id=workspace_id,
            limit=limit,
            offset=offset,
        )
        items = [ConversationRead.model_validate(c) for c in rows]
        return Page(items=items, total=total, limit=limit, offset=offset)

    async def create(self, user: User, data: ConversationCreate) -> Conversation:
        """A new conversation. In a workspace, the model defaults to the workspace's."""
        default_model = settings.LLM_CHAT_MODEL
        if data.workspace_id:
            access = await self.workspaces.require_role(
                user, data.workspace_id, WorkspaceRole.VIEWER
            )
            default_model = access.workspace.default_model or default_model
        conversation = self.conversations.add(
            Conversation(
                user_id=user.id,
                workspace_id=data.workspace_id,
                model=check_model(data.model or default_model),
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
        if changes.get("workspace_id") is not None:
            await self.workspaces.require_role(user, changes["workspace_id"], WorkspaceRole.VIEWER)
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
        workspace_prompt = None
        if conversation.workspace_id:
            # Checked on every message: someone removed from the workspace loses access now.
            access = await WorkspaceService(self.session).require_role(
                user, conversation.workspace_id, WorkspaceRole.VIEWER
            )
            workspace_prompt = access.workspace.system_prompt
        model = check_model(data.model) if data.model else conversation.model
        recent = await self.messages.recent_history(conversation.id, HISTORY_LIMIT)
        prompt = build_prompt(
            question=data.content,
            history=[{"role": m.role, "content": m.content} for m in reversed(recent)],
            model=model,
            system_prompt=join_prompts(workspace_prompt, conversation.system_prompt),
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
