import uuid

from sqlmodel import col, delete, func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.document import DocumentChunk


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
