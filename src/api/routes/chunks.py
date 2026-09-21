# /src/api/routes/chunks.py
"""Reading chunks back by id — the passage behind a citation.

A citation stores point IDs, not text (D34: the text lives in Qdrant under exactly
those IDs, and copying it into every transcript row would multiply the table by the
corpus). This is the one read that turns an ID back into the passage a claim rests
on, so a client can show *where* in the document an answer came from.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, status
from pydantic import BaseModel

from api.auth import OwnedNotebook
from api.dependencies import VectorStoreDep
from api.errors import ErrorResponse

router = APIRouter(tags=["chunks"])

# A citation card asks for one claim's chunks; an answer rarely cites more than ten
# in all. The cap keeps a crafted request from turning this into a corpus export.
MAX_CHUNK_IDS = 20


class ChunkResponse(BaseModel):
    """One stored chunk as a reader needs it: the text and where it sits.

    No vector, no `char_start`/`char_end`: those serve retrieval and evaluation, not
    a person reading the passage.
    """

    chunk_id: uuid.UUID
    source_id: uuid.UUID
    source_type: str
    chunk_index: int
    text: str
    section_path: list[str]
    page_number: int | None
    url: str | None


class ChunkListResponse(BaseModel):
    items: list[ChunkResponse]


@router.get(
    "/notebooks/{notebook_id}/chunks",
    response_model=ChunkListResponse,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def get_chunks(
    notebook: OwnedNotebook,
    vector_store: VectorStoreDep,
    ids: Annotated[list[uuid.UUID], Query(min_length=1, max_length=MAX_CHUNK_IDS)],
) -> ChunkListResponse:
    """The chunks behind these IDs, in the order asked for.

    Scoped to the notebook inside Qdrant (`VectorStore.get_chunks`), so an ID from
    another notebook reads nothing rather than being refused — the same answer as an
    ID that does not exist, which is what a 404 elsewhere would also say. An ID
    whose source was deleted, or re-ingested into fewer chunks, is simply missing
    from `items`: the citation outlives its passage, and the client shows the claim
    alone.
    """
    chunks = await vector_store.get_chunks(notebook.id, ids)
    return ChunkListResponse(
        items=[
            ChunkResponse(
                chunk_id=chunk.point_id,
                source_id=chunk.source_id,
                source_type=chunk.source_type,
                chunk_index=chunk.chunk_index,
                text=chunk.text,
                section_path=chunk.section_path,
                page_number=chunk.page_number,
                url=chunk.url,
            )
            for chunk in chunks
        ]
    )
