# /src/api/routes/chunks.py

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, status
from pydantic import BaseModel

from api.auth import OwnedNotebook
from api.dependencies import VectorStoreDep
from api.errors import ErrorResponse

router = APIRouter(tags=["chunks"])

MAX_CHUNK_IDS = 20


class ChunkResponse(BaseModel):
    """One stored chunk as a reader needs it: the text and where it sits."""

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
    """The chunks behind these IDs, in the order asked for."""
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
