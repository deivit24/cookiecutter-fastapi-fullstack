import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, status

from app.api.deps import CurrentUser, UserRateLimit
from app.core.config import settings
from app.core.db import SessionDep
from app.core.pagination import PaginationDep
from app.core.schemas import Message, Page
from app.core.sse import EventStreamResponse
from app.schemas.chat import MessageCreate
from app.schemas.conversation import (
    ConversationCreate,
    ConversationDetail,
    ConversationRead,
    ConversationUpdate,
)
from app.services.chat import ChatService
from app.services.conversation import ConversationService

conversations_router = APIRouter(prefix="/conversations", tags=["conversations"])


def get_conversation_service(session: SessionDep) -> ConversationService:
    return ConversationService(session)


def get_chat_service(session: SessionDep) -> ChatService:
    return ChatService(session)


ConversationServiceDep = Annotated[ConversationService, Depends(get_conversation_service)]
ChatServiceDep = Annotated[ChatService, Depends(get_chat_service)]


@conversations_router.get("", response_model=Page[ConversationRead])
async def list_conversations(
    user: CurrentUser,
    page: PaginationDep,
    service: ConversationServiceDep,
    archived: bool = False,
    q: Annotated[str | None, Query(max_length=200, description="Search in titles")] = None,
    workspace_id: uuid.UUID | None = None,
) -> Page[ConversationRead]:
    """Your conversations: pinned first, then the most recently active."""
    return await service.list_page(
        user,
        archived=archived,
        query=q,
        workspace_id=workspace_id,
        limit=page.limit,
        offset=page.offset,
    )


@conversations_router.post("", response_model=ConversationRead, status_code=status.HTTP_201_CREATED)
async def create_conversation(
    data: ConversationCreate, user: CurrentUser, service: ConversationServiceDep
) -> ConversationRead:
    return ConversationRead.model_validate(await service.create(user, data))


@conversations_router.get("/{conversation_id}", response_model=ConversationDetail)
async def get_conversation(
    conversation_id: uuid.UUID, user: CurrentUser, service: ConversationServiceDep
) -> ConversationDetail:
    """The conversation and all of its messages, oldest first."""
    return await service.detail(user, conversation_id)


@conversations_router.patch("/{conversation_id}", response_model=ConversationRead)
async def update_conversation(
    conversation_id: uuid.UUID,
    data: ConversationUpdate,
    user: CurrentUser,
    service: ConversationServiceDep,
) -> ConversationRead:
    return ConversationRead.model_validate(await service.update(user, conversation_id, data))


@conversations_router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: uuid.UUID, user: CurrentUser, service: ConversationServiceDep
) -> None:
    await service.delete(user, conversation_id)


@conversations_router.post(
    "/{conversation_id}/messages",
    response_class=EventStreamResponse,
    responses={status.HTTP_200_OK: {"content": {"text/event-stream": {}}}},
    dependencies=[
        Depends(UserRateLimit("chat-messages", limit=settings.CHAT_MESSAGES_PER_MINUTE, window=60))
    ],
)
async def send_message(
    conversation_id: uuid.UUID,
    data: MessageCreate,
    user: CurrentUser,
    request: Request,
    service: ChatServiceDep,
) -> EventStreamResponse:
    """Send a message and stream the reply as server-sent events.

    Events, in order: `message.created` {user_message_id, assistant_message_id}; in a
    workspace with ready documents and `use_kb`, `retrieval` {status: ok|unavailable,
    citations: [{n, chunk_id, document_id, filename, page, score}], message?}; any number of
    `delta` {text}, then `usage` {prompt_tokens, completion_tokens, cost_usd} and `done`
    {status: complete|cancelled}, or a single `error` {message, code}.

    `unavailable` means the knowledge base could not be searched (usually the embedding model
    is down): the reply is still written, without context.
    """
    stream = await service.start(user, conversation_id, data)
    return EventStreamResponse(stream.events(request.is_disconnected))


@conversations_router.post(
    "/{conversation_id}/messages/{message_id}/stop",
    response_model=Message,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(UserRateLimit("chat-stop", limit=60, window=60))],
)
async def stop_message(
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    user: CurrentUser,
    service: ChatServiceDep,
) -> Message:
    """Ask a streaming reply to stop. It ends with `done` {status: cancelled}, text kept."""
    await service.request_stop(user, conversation_id, message_id)
    return Message(detail="Stop requested")
