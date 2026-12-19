"""HTTP routes. No business rules here."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.security import OAuth2PasswordRequestForm

from app.core.config import settings
from app.core.db import SessionDep
from app.core.pagination import PaginationDep
from app.core.rate_limit import RateLimit
from app.core.schemas import Message, Page
from app.core.sse import EventStreamResponse
from app.deps import CurrentUser, SuperUser, UserRateLimit
from app.schemas import (
    ConversationCreate,
    ConversationDetail,
    ConversationRead,
    ConversationUpdate,
    EmailRequest,
    LLMHealth,
    MessageCreate,
    ModelList,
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
from app.services import AuthService, ChatService, ConversationService, LLMService, UserService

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


llm_router = APIRouter(tags=["llm"])


def get_llm_service() -> LLMService:
    return LLMService()


LLMServiceDep = Annotated[LLMService, Depends(get_llm_service)]


@llm_router.get("/models", response_model=ModelList)
async def list_models(_: CurrentUser, service: LLMServiceDep) -> ModelList:
    """Models the chat model picker may offer."""
    return await service.list_models()


@llm_router.get(
    "/health/llm",
    response_model=LLMHealth,
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": LLMHealth}},
)
async def llm_health(_: SuperUser, response: Response, service: LLMServiceDep) -> LLMHealth:
    """One tiny completion and one embedding against the real endpoint. Useful after deploys."""
    health = await service.health()
    if health.status != "ok":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return health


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
) -> Page[ConversationRead]:
    """Your conversations: pinned first, then the most recently active."""
    return await service.list_page(
        user, archived=archived, query=q, limit=page.limit, offset=page.offset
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

    Events, in order: `message.created` {user_message_id, assistant_message_id}, any number
    of `delta` {text}, then `usage` {prompt_tokens, completion_tokens, cost_usd} and `done`
    {status: complete|cancelled}, or a single `error` {message, code}.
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
