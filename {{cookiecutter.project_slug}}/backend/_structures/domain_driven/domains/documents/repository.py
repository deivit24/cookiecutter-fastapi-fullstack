import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, Float, Text, bindparam, cast, literal_column, text
from sqlalchemy.dialects.postgresql import TSQUERY
from sqlmodel import col, delete, func, or_, select, update
from sqlmodel.ext.asyncio.session import AsyncSession

from app.domains.documents.models import (
    EMBEDDING_TYPE,
    Document,
    DocumentChunk,
    DocumentStatus,
    document_chunks_tsv,
)

# Statuses an ingest task may (re)start from: a retry finds its own `processing`.
INGESTIBLE = (DocumentStatus.QUEUED, DocumentStatus.PROCESSING)
# Statuses a reindex of a whole workspace starts again from.
REQUEUEABLE = (DocumentStatus.READY, DocumentStatus.FAILED)


def _embedded_differently(model: str, dimensions: int) -> ColumnElement[bool]:
    return or_(
        col(Document.embedding_model).is_distinct_from(model),
        col(Document.embedding_dimensions).is_distinct_from(dimensions),
    )


class DocumentRepository:
    """Every query here skips soft-deleted documents unless its name says otherwise."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, document_id: uuid.UUID) -> Document | None:
        result = await self.session.exec(
            select(Document).where(Document.id == document_id, col(Document.deleted_at).is_(None))
        )
        return result.first()

    async def get_including_deleted(self, document_id: uuid.UUID) -> Document | None:
        return await self.session.get(Document, document_id)

    async def get_by_sha256(self, workspace_id: uuid.UUID, sha256: str) -> Document | None:
        result = await self.session.exec(
            select(Document).where(
                Document.workspace_id == workspace_id,
                Document.sha256 == sha256,
                col(Document.deleted_at).is_(None),
            )
        )
        return result.first()

    async def list_for_workspace(
        self, workspace_id: uuid.UUID, status: str | None = None
    ) -> list[Document]:
        """Newest first."""
        query = select(Document).where(
            Document.workspace_id == workspace_id, col(Document.deleted_at).is_(None)
        )
        if status:
            query = query.where(Document.status == status)
        result = await self.session.exec(query.order_by(col(Document.created_at).desc()))
        return list(result.all())

    async def lock(self, document_id: uuid.UUID) -> Document | None:
        """The document, row-locked until the transaction ends (None if gone or deleted)."""
        result = await self.session.exec(
            select(Document)
            .where(Document.id == document_id, col(Document.deleted_at).is_(None))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.first()

    async def claim(self, document_id: uuid.UUID) -> bool:
        """Mark a queued document `processing`. False if it isn't waiting to be ingested."""
        result = await self.session.exec(
            update(Document)
            .where(
                col(Document.id) == document_id,
                col(Document.status).in_(INGESTIBLE),
                col(Document.deleted_at).is_(None),
            )
            .values(status=DocumentStatus.PROCESSING, error=None)
        )
        return result.rowcount == 1

    async def fail(self, document_id: uuid.UUID, error: str) -> None:
        await self.session.exec(
            update(Document)
            .where(col(Document.id) == document_id, col(Document.deleted_at).is_(None))
            .values(status=DocumentStatus.FAILED, error=error)
        )

    async def soft_delete_in_workspace(self, workspace_id: uuid.UUID, now: datetime) -> None:
        await self.session.exec(
            update(Document)
            .where(col(Document.workspace_id) == workspace_id, col(Document.deleted_at).is_(None))
            .values(deleted_at=now)
        )

    async def fail_processing_before(self, cutoff: datetime, error: str) -> int:
        result = await self.session.exec(
            update(Document)
            .where(
                col(Document.status) == DocumentStatus.PROCESSING,
                col(Document.updated_at) < cutoff,
                col(Document.deleted_at).is_(None),
            )
            .values(status=DocumentStatus.FAILED, error=error)
        )
        return result.rowcount

    async def queued_before(self, cutoff: datetime) -> list[uuid.UUID]:
        result = await self.session.exec(
            select(Document.id).where(
                Document.status == DocumentStatus.QUEUED,
                col(Document.updated_at) < cutoff,
                col(Document.deleted_at).is_(None),
            )
        )
        return list(result.all())

    async def purgeable_including_deleted(
        self, deleted_before: datetime, abandoned_before: datetime
    ) -> list[Document]:
        """Deleted documents, and uploads that were started but never completed."""
        result = await self.session.exec(
            select(Document).where(
                or_(
                    col(Document.deleted_at) < deleted_before,
                    (col(Document.status) == DocumentStatus.PENDING_UPLOAD)
                    & (col(Document.created_at) < abandoned_before),
                )
            )
        )
        return list(result.all())

    async def existing_ids_including_deleted(self, ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
        wanted = list(ids)
        if not wanted:
            return set()
        result = await self.session.exec(select(Document.id).where(col(Document.id).in_(wanted)))
        return set(result.all())

    async def any_in_workspace_including_deleted(self, workspace_id: uuid.UUID) -> bool:
        result = await self.session.exec(
            select(Document.id).where(Document.workspace_id == workspace_id).limit(1)
        )
        return result.first() is not None

    async def any_ready(self, workspace_id: uuid.UUID) -> bool:
        """Whether the workspace has a document retrieval can search (uses the status index)."""
        result = await self.session.exec(
            select(Document.id)
            .where(
                Document.workspace_id == workspace_id,
                Document.status == DocumentStatus.READY,
                col(Document.deleted_at).is_(None),
            )
            .limit(1)
        )
        return result.first() is not None

    async def stale_workspace_ids(self, model: str, dimensions: int) -> list[uuid.UUID]:
        """Workspaces with a ready document embedded with another model or size."""
        result = await self.session.exec(
            select(Document.workspace_id)
            .where(
                Document.status == DocumentStatus.READY,
                col(Document.deleted_at).is_(None),
                _embedded_differently(model, dimensions),
            )
            .distinct()
        )
        return list(result.all())

    async def requeue_in_workspace(
        self, workspace_id: uuid.UUID, *, stale_for: tuple[str, int] | None
    ) -> list[tuple[uuid.UUID, bool]]:
        """Queue a workspace's documents to be embedded again: [(id, was ready)].

        With `stale_for=(model, dimensions)`, only the ready documents embedded with another
        model or size. Without it, every ready and failed document. Documents that are
        already queued or processing are left alone.
        """
        query = select(Document.id, Document.status).where(
            Document.workspace_id == workspace_id, col(Document.deleted_at).is_(None)
        )
        if stale_for is None:
            query = query.where(col(Document.status).in_(REQUEUEABLE))
        else:
            query = query.where(
                Document.status == DocumentStatus.READY, _embedded_differently(*stale_for)
            )
        rows = (await self.session.exec(query.with_for_update())).all()
        if rows:
            await self.session.exec(
                update(Document)
                .where(col(Document.id).in_([row[0] for row in rows]))
                .values(status=DocumentStatus.QUEUED, error=None)
            )
        return [(document_id, status == DocumentStatus.READY) for document_id, status in rows]

    def add(self, document: Document) -> Document:
        self.session.add(document)
        return document

    async def delete(self, document: Document) -> None:
        """Hard delete. Its chunks go with it (ON DELETE CASCADE)."""
        await self.session.delete(document)


# Candidates the HNSW scan looks at. It must be at least the LIMIT, or fewer rows come back.
HNSW_EF_SEARCH = 100
RRF_K = 60  # reciprocal rank fusion: score = sum of 1 / (RRF_K + rank) over both lists


@dataclass(frozen=True)
class ChunkMatch:
    chunk: DocumentChunk
    filename: str
    # Vector search: cosine similarity (1 = same direction). Hybrid: the fused RRF score.
    score: float


def _searchable(workspace_id: uuid.UUID) -> tuple[ColumnElement[bool], ...]:
    """Chunks retrieval may return: this workspace only, of ready, undeleted documents."""
    return (
        col(DocumentChunk.workspace_id) == workspace_id,
        col(Document.status) == DocumentStatus.READY,
        col(Document.deleted_at).is_(None),
    )


def _cosine_distance(embedding: list[float]) -> ColumnElement[float]:
    """`embedding <=> query`, with the query cast to the column's type (vector or halfvec),
    so the operator is the one the HNSW index was built for and the planner can use it."""
    query = bindparam("query_embedding", embedding, type_=EMBEDDING_TYPE)
    return col(DocumentChunk.embedding).op("<=>", return_type=Float)(cast(query, EMBEDDING_TYPE))


def _any_word_query(query_text: str) -> ColumnElement[Any]:
    """websearch_to_tsquery('english', ...) with its terms OR-ed instead of AND-ed.

    It still parses, stems and drops stop words (and keeps "quoted phrases" and -exclusions),
    but a question must not need every one of its words in one chunk to match: ts_rank_cd
    ranks the chunks that cover more of them higher.
    """
    parsed = func.websearch_to_tsquery(
        literal_column("'english'::regconfig"), bindparam("query_text", query_text)
    )
    return cast(func.replace(cast(parsed, Text), " & ", " | "), TSQUERY)


def _nearest_conditions(
    workspace_id: uuid.UUID, distance: ColumnElement[float], min_similarity: float
) -> list[ColumnElement[bool]]:
    conditions = list(_searchable(workspace_id))
    if min_similarity > 0:
        conditions.append(distance <= 1 - min_similarity)
    return conditions


class ChunkRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def replace_for_document(
        self, document_id: uuid.UUID, chunks: list[DocumentChunk]
    ) -> None:
        """Swap a document's chunks. Run it in the transaction that marks the document ready."""
        await self.session.exec(
            delete(DocumentChunk).where(col(DocumentChunk.document_id) == document_id)
        )
        self.session.add_all(chunks)

    async def list_page(
        self, document_id: uuid.UUID, *, limit: int, offset: int
    ) -> tuple[list[DocumentChunk], int]:
        condition = col(DocumentChunk.document_id) == document_id
        total = (
            await self.session.exec(
                select(func.count()).select_from(DocumentChunk).where(condition)
            )
        ).one()
        rows = await self.session.exec(
            select(DocumentChunk)
            .where(condition)
            .order_by(col(DocumentChunk.ordinal))
            .limit(limit)
            .offset(offset)
        )
        return list(rows.all()), total

    # Retrieval. Every query filters on workspace_id here, never in the caller. ------------

    async def search_vector(
        self,
        workspace_id: uuid.UUID,
        embedding: list[float],
        *,
        limit: int,
        min_similarity: float = 0.0,
    ) -> list[ChunkMatch]:
        """The `limit` chunks nearest to `embedding`, most similar first."""
        await self._tune_hnsw(limit)
        distance = _cosine_distance(embedding)
        query = (
            select(DocumentChunk, Document.filename, distance.label("distance"))
            .join(Document, col(Document.id) == col(DocumentChunk.document_id))
            .where(*_nearest_conditions(workspace_id, distance, min_similarity))
            .order_by(distance)
            .limit(limit)
        )
        rows = (await self.session.exec(query)).all()
        matches = [ChunkMatch(chunk, filename, 1 - d) for chunk, filename, d in rows]
        # An iterative scan in relaxed order can return neighbours slightly out of order.
        return sorted(matches, key=lambda m: m.score, reverse=True)

    async def search_hybrid(
        self,
        workspace_id: uuid.UUID,
        embedding: list[float],
        query_text: str,
        *,
        limit: int,
        candidates: int,
        min_similarity: float = 0.0,
    ) -> list[ChunkMatch]:
        """Vector and full-text candidates fused with reciprocal rank fusion, best first.

        Each list contributes its top `candidates`. `min_similarity` filters the vector list
        only: a keyword match is evidence on its own, even when the embedding disagrees.
        """
        await self._tune_hnsw(candidates)
        distance = _cosine_distance(embedding)
        nearest = (
            select(col(DocumentChunk.id).label("id"), distance.label("distance"))
            .join(Document, col(Document.id) == col(DocumentChunk.document_id))
            .where(*_nearest_conditions(workspace_id, distance, min_similarity))
            .order_by(distance)
            .limit(candidates)
            .subquery("nearest")
        )
        vec = select(
            nearest.c.id, func.row_number().over(order_by=nearest.c.distance).label("r")
        ).cte("vec")

        tsquery = _any_word_query(query_text)
        rank = func.ts_rank_cd(document_chunks_tsv, tsquery)
        matched = (
            select(col(DocumentChunk.id).label("id"), rank.label("rank"))
            .join(Document, col(Document.id) == col(DocumentChunk.document_id))
            .where(*_searchable(workspace_id), document_chunks_tsv.op("@@")(tsquery))
            .order_by(rank.desc())
            .limit(candidates)
            .subquery("matched")
        )
        kw = select(
            matched.c.id, func.row_number().over(order_by=matched.c.rank.desc()).label("r")
        ).cte("kw")

        fused_score: ColumnElement[Any] = func.coalesce(1.0 / (RRF_K + vec.c.r), 0.0) + (
            func.coalesce(1.0 / (RRF_K + kw.c.r), 0.0)
        )
        fused = (
            select(func.coalesce(vec.c.id, kw.c.id).label("id"), fused_score.label("score"))
            .select_from(vec.join(kw, vec.c.id == kw.c.id, full=True))
            .subquery("fused")
        )
        query = (
            select(DocumentChunk, Document.filename, fused.c.score)
            .join(fused, fused.c.id == col(DocumentChunk.id))
            .join(Document, col(Document.id) == col(DocumentChunk.document_id))
            .order_by(fused.c.score.desc(), col(DocumentChunk.id))
            .limit(limit)
        )
        rows = (await self.session.exec(query)).all()
        return [ChunkMatch(chunk, filename, float(score)) for chunk, filename, score in rows]

    async def _tune_hnsw(self, limit: int) -> None:
        """Settings for this transaction's HNSW scans.

        `iterative_scan` (pgvector 0.8+) keeps scanning when the workspace filter removes
        most of the nearest neighbours, so a small workspace in a big table still gets
        `limit` rows. Older pgvector ignores it (with a warning in the server log).
        """
        ef_search = max(HNSW_EF_SEARCH, limit)
        await self.session.exec(text(f"SET LOCAL hnsw.ef_search = {ef_search}"))  # type: ignore[call-overload]
        await self.session.exec(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))  # type: ignore[call-overload]
