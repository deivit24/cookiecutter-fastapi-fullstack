import uuid
from collections.abc import Iterable
from datetime import datetime

from sqlmodel import col, delete, func, or_, select, update
from sqlmodel.ext.asyncio.session import AsyncSession

from app.domains.documents.models import Document, DocumentChunk, DocumentStatus

# Statuses an ingest task may (re)start from: a retry finds its own `processing`.
INGESTIBLE = (DocumentStatus.QUEUED, DocumentStatus.PROCESSING)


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

    def add(self, document: Document) -> Document:
        self.session.add(document)
        return document

    async def delete(self, document: Document) -> None:
        """Hard delete. Its chunks go with it (ON DELETE CASCADE)."""
        await self.session.delete(document)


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
