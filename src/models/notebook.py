# /src/models/notebook.py

import uuid

from sqlalchemy import ForeignKey, Index, String, Text, desc
from sqlalchemy.orm import Mapped, mapped_column

from models.base import JSON_LIST, Base, TimestampMixin


class Notebook(TimestampMixin, Base):
    """A notebook is a collection of sources and chat sessions."""

    __tablename__ = "notebooks"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    starter_questions: Mapped[list | None] = mapped_column(JSON_LIST, nullable=True)
    starter_fingerprint: Mapped[str | None] = mapped_column(String(64))

    __table_args__ = (
        Index("ix_notebooks_user_id_updated_at", user_id, desc("updated_at")),
    )
