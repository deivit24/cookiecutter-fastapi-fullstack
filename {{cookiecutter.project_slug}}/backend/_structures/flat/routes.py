"""HTTP routes. No business rules here."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from fastapi.security import OAuth2PasswordRequestForm

from app.core.db import SessionDep
from app.core.pagination import PaginationDep
from app.core.rate_limit import RateLimit
from app.core.schemas import Message, Page
from app.deps import CurrentUser, SuperUser
from app.schemas import (
    EmailRequest,
    LLMHealth,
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
from app.services import AuthService, LLMService, UserService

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
