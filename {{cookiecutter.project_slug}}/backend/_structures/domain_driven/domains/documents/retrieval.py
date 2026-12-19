"""Retrieval: find the passages of a workspace's documents that answer a question."""

import uuid
from dataclasses import dataclass

from sqlmodel.ext.asyncio.session import AsyncSession

from app.core import llm
from app.core.config import settings
from app.domains.documents.repository import ChunkMatch, ChunkRepository, DocumentRepository
from app.domains.documents.schemas import SearchHit, SearchRequest
from app.domains.users.models import User
from app.domains.workspaces.models import WorkspaceRole
from app.domains.workspaces.service import WorkspaceService

# How many candidates each list (vector, keyword) brings to the fusion in hybrid search.
HYBRID_CANDIDATES = 40


@dataclass(frozen=True)
class RetrievedChunk:
    """One passage, ranked: what the prompt quotes and what a citation points at."""

    chunk_id: uuid.UUID
    document_id: uuid.UUID
    filename: str
    content: str
    page: int | None
    page_end: int | None
    headings: list[str]
    score: float

    @classmethod
    def from_match(cls, match: ChunkMatch) -> "RetrievedChunk":
        meta = match.chunk.meta
        return cls(
            chunk_id=match.chunk.id,
            document_id=match.chunk.document_id,
            filename=match.filename,
            content=match.chunk.content,
            page=meta.get("page"),
            page_end=meta.get("page_end"),
            headings=list(meta.get("headings") or []),
            score=match.score,
        )


def search_query(question: str) -> str:
    """The text that is embedded and searched for.

    Phase 5 hook: rewrite follow-ups ("and the second one?") into a standalone question with
    LLM_TITLE_MODEL and the recent history. It costs a completion per message, so make it
    optional.
    """
    return question


def rerank(query: str, chunks: list[RetrievedChunk], k: int) -> list[RetrievedChunk]:
    """The best `k` of `chunks`.

    Phase 5 hook: with RERANK_MODEL set, fetch about HYBRID_CANDIDATES chunks instead of `k`
    and order them with a reranker (through app.core.llm) before cutting to `k`.
    """
    return chunks[:k]


async def has_ready_documents(session: AsyncSession, workspace_id: uuid.UUID) -> bool:
    """Whether there is anything to search: no ready document means no retrieval at all."""
    return await DocumentRepository(session).any_ready(workspace_id)


async def retrieve(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    query: str,
    *,
    k: int | None = None,
    user_id: str | None = None,
) -> list[RetrievedChunk]:
    """The `k` (RAG_TOP_K) best passages of `workspace_id` for `query`, best first.

    The query is embedded before the session runs anything, so a fresh session holds no
    connection while waiting for the embedding. Raises the `app.core.llm` errors
    (ServiceUnavailable, BadGateway...) when the query can't be embedded.
    """
    k = k or settings.RAG_TOP_K
    [embedding] = await llm.embed([query], user_id=user_id)
    chunks = ChunkRepository(session)
    if settings.RAG_HYBRID_SEARCH:
        matches = await chunks.search_hybrid(
            workspace_id,
            embedding,
            query,
            limit=k,
            candidates=max(HYBRID_CANDIDATES, k),
            min_similarity=settings.RAG_MIN_SCORE,
        )
    else:
        matches = await chunks.search_vector(
            workspace_id, embedding, limit=k, min_similarity=settings.RAG_MIN_SCORE
        )
    return rerank(query, [RetrievedChunk.from_match(m) for m in matches], k)


class RetrievalService:
    """`POST /workspaces/{id}/search`: retrieval on its own, to see what a question finds."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.workspaces = WorkspaceService(session)

    async def search(
        self, user: User, workspace_id: uuid.UUID, data: SearchRequest
    ) -> list[SearchHit]:
        await self.workspaces.require_role(user, workspace_id, WorkspaceRole.VIEWER)
        if not await has_ready_documents(self.session, workspace_id):
            return []
        chunks = await retrieve(
            self.session, workspace_id, search_query(data.query), k=data.k, user_id=str(user.id)
        )
        return [
            SearchHit(
                chunk_id=c.chunk_id,
                document_id=c.document_id,
                filename=c.filename,
                page=c.page,
                page_end=c.page_end,
                headings=c.headings,
                content=c.content,
                score=c.score,
            )
            for c in chunks
        ]
