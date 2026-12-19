import uuid

from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.core.exceptions import NotFound
from app.core.models import utcnow
from app.core.schemas import Page
from app.models.conversation import Conversation
from app.models.user import User
from app.models.workspace import WorkspaceRole
from app.repositories.conversation import ConversationRepository
from app.repositories.message import MessageRepository
from app.schemas.conversation import (
    ConversationCreate,
    ConversationDetail,
    ConversationRead,
    ConversationUpdate,
    MessageRead,
)
from app.services.llm import check_model
from app.services.workspace import WorkspaceService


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
