# /src/models/__init__.py
"""ORM models.

Every model must be imported here. Alembic autogenerate only sees what has been
registered on Base.metadata by import time, and a table missing from metadata reads
as "drop this table" in the generated migration.
"""

from models.admin_action import AdminAction, AdminActionTarget, AdminActionType
from models.base import Base, TimestampMixin
from models.chat import (
    ChatAnswer,
    ChatCitation,
    ChatCitationChunk,
    ChatMessage,
    ChatSession,
)
from models.ingestion_job import IngestionJob
from models.llm_call import LlmCall, LlmCallStatus
from models.notebook import Notebook
from models.source import Source
from models.user import User, UserRole

__all__ = [
    "AdminAction",
    "AdminActionTarget",
    "AdminActionType",
    "Base",
    "ChatAnswer",
    "ChatCitation",
    "ChatCitationChunk",
    "ChatMessage",
    "ChatSession",
    "IngestionJob",
    "LlmCall",
    "LlmCallStatus",
    "Notebook",
    "TimestampMixin",
    "Source",
    "User",
    "UserRole",
]
