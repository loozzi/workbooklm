# /src/models/notebook.py

import uuid

from sqlalchemy import ForeignKey, Index, String, Text, desc
from sqlalchemy.orm import Mapped, mapped_column

from models.base import Base, TimestampMixin


class Notebook(TimestampMixin, Base):
    """A notebook is a collection of sources and chat sessions.

    The notebook is the unit of ownership and sharing. A user can have many
    notebooks, and a notebook can be shared with many users. A notebook is the
    root of the hierarchy that contains sources and chat sessions.
    """

    __tablename__ = "notebooks"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("ix_notebooks_user_id_updated_at", user_id, desc("updated_at")),
    )

