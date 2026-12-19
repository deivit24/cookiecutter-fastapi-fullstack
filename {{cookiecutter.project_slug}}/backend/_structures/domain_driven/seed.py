"""Demo data for local development. Safe to run repeatedly.

The demo document goes through the real pipeline: it is uploaded, then the ingest worker
parses, chunks and embeds it. Nothing here calls the LLM, so seeding works without one; if
the LLM can't be reached, the document ends as `failed` with the reason, and can be reindexed.
"""

import contextlib
import io

from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.exceptions import Conflict
from app.core.security import hash_password
from app.domains.documents.service import DocumentService
from app.domains.users.models import User
from app.domains.users.repository import UserRepository
from app.domains.workspaces.models import Workspace, WorkspaceMember, WorkspaceRole
from app.domains.workspaces.repository import WorkspaceRepository
from app.domains.workspaces.service import WorkspaceService

DEMO_USERNAME = "demo"
DEMO_PASSWORD = "demo-password"
DEMO_WORKSPACE_SLUG = "demo"
DEMO_DOCUMENT_NAME = "getting-started.md"
DEMO_DOCUMENT = """# Getting started

This demo workspace holds one small document, so the knowledge base has something in it.

## Uploading documents

Open the workspace, then drop PDF, Word, Markdown, text, CSV or HTML files on the Documents
tab. Each file is parsed, split into chunks and embedded by the ingest worker. Its status
moves from queued to processing to ready.

## When a document fails

A failed document shows why. The usual reasons are a file that can't be read, or an LLM
endpoint that can't be reached. Fix the cause, then reindex the document.
"""


async def seed_database(session: AsyncSession) -> None:
    user = await _demo_user(session)
    await WorkspaceService(session).ensure_personal(user)
    workspace = await _demo_workspace(session, user)
    with contextlib.suppress(Conflict):  # seeded before: the same file is only kept once
        await DocumentService(session).upload_file(
            user,
            workspace.id,
            filename=DEMO_DOCUMENT_NAME,
            content_type="text/markdown",
            file=io.BytesIO(DEMO_DOCUMENT.encode()),
        )


async def _demo_user(session: AsyncSession) -> User:
    users = UserRepository(session)
    user = await users.get_by_username(DEMO_USERNAME)
    if user is None:
        user = users.add(
            User(
                username=DEMO_USERNAME,
                email=f"{DEMO_USERNAME}@example.com",
                full_name="Demo User",
                hashed_password=hash_password(DEMO_PASSWORD),
                is_verified=True,
            )
        )
        await session.commit()
    return user


async def _demo_workspace(session: AsyncSession, owner: User) -> Workspace:
    workspaces = WorkspaceRepository(session)
    workspace = await workspaces.get_by_slug(DEMO_WORKSPACE_SLUG)
    if workspace is None:
        workspace = workspaces.add(
            Workspace(
                name="Demo workspace",
                slug=DEMO_WORKSPACE_SLUG,
                description="A sample knowledge base with one document.",
                owner_id=owner.id,
            )
        )
        await session.flush()
        session.add(
            WorkspaceMember(workspace_id=workspace.id, user_id=owner.id, role=WorkspaceRole.OWNER)
        )
        await session.commit()
    return workspace
