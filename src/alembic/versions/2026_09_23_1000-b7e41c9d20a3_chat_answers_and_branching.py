"""chat_answers_and_branching

Splits answers out of `chat_messages` into `chat_answers` and turns a conversation
into a tree (D40): a question hangs off the answer it was asked after
(`chat_messages.parent_answer_id`), an answer is one of N attempts at one question
(`chat_answers.variant_index`), and `chat_sessions.active_answer_id` is the single
pointer saying which branch the conversation currently is.

Backfill keeps the assistant row's UUID as its answer's id. That is what makes the
two dependent tables a rename rather than a lookup: `chat_citations.message_id` and
`llm_calls.message_id` already hold exactly the values their `answer_id` needs.

An assistant row with no question before it — impossible through the API, but not
impossible in a database — is dropped rather than migrated, since `message_id` is
NOT NULL and there is nothing to point it at.

**Downgrade is lossy.** A flat transcript cannot represent a branched one, so it
keeps the active branch and discards every other variant and everything hanging off
them. Alembic will not say so; this docstring is the only warning.

Revision ID: b7e41c9d20a3
Revises: fdc29661b19f
Create Date: 2026-09-23 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


# revision identifiers, used by Alembic.
revision: str = 'b7e41c9d20a3'
down_revision: Union[str, Sequence[str], None] = 'fdc29661b19f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


JSON_LIST = sa.JSON().with_variant(JSONB(), "postgresql")

# Lightweight table stubs for the data moves. Only the columns the backfill touches,
# so this migration keeps working when the models grow columns it knows nothing about.
messages = sa.table(
    "chat_messages",
    sa.column("id", sa.Uuid()),
    sa.column("session_id", sa.Uuid()),
    sa.column("parent_answer_id", sa.Uuid()),
    sa.column("role", sa.String()),
    sa.column("position", sa.Integer()),
    sa.column("depth", sa.Integer()),
    sa.column("content", sa.Text()),
    sa.column("model_name", sa.String()),
    sa.column("stopped", sa.Boolean()),
    sa.column("retrieved_chunks_json", JSON_LIST),
    sa.column("created_at", sa.DateTime(timezone=True)),
    sa.column("updated_at", sa.DateTime(timezone=True)),
)
answers = sa.table(
    "chat_answers",
    sa.column("id", sa.Uuid()),
    sa.column("message_id", sa.Uuid()),
    sa.column("variant_index", sa.Integer()),
    sa.column("content", sa.Text()),
    sa.column("model_name", sa.String()),
    sa.column("stopped", sa.Boolean()),
    sa.column("retrieved_chunks_json", JSON_LIST),
    sa.column("created_at", sa.DateTime(timezone=True)),
    sa.column("updated_at", sa.DateTime(timezone=True)),
)
sessions = sa.table(
    "chat_sessions",
    sa.column("id", sa.Uuid()),
    sa.column("active_answer_id", sa.Uuid()),
)


def _neighbour(role: str, before: bool = True):
    """The id of the nearest row of `role` in the same session, by `position`.

    One correlated subquery serves both directions the backfill needs: the question
    an answer replies to (the nearest `user` row before it) and the answer a
    follow-up was asked after (the nearest `assistant` row before it).
    """
    other = messages.alias("other")
    comparison = other.c.position < messages.c.position if before else other.c.position > messages.c.position
    return (
        sa.select(other.c.id)
        .where(
            other.c.session_id == messages.c.session_id,
            other.c.role == role,
            comparison,
        )
        .order_by(other.c.position.desc() if before else other.c.position.asc())
        .limit(1)
        .scalar_subquery()
    )


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'chat_answers',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('message_id', sa.Uuid(), nullable=False),
        sa.Column('variant_index', sa.Integer(), nullable=False),
        sa.Column('content', sa.Text(), nullable=False),
        sa.Column('model_name', sa.String(length=100), nullable=True),
        sa.Column('stopped', sa.Boolean(), nullable=False),
        sa.Column('retrieved_chunks_json', JSON_LIST, nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('variant_index >= 1', name=op.f('ck_chat_answers_variant_index_starts_at_one')),
        sa.ForeignKeyConstraint(['message_id'], ['chat_messages.id'], name=op.f('fk_chat_answers_message_id_chat_messages'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_chat_answers')),
        sa.UniqueConstraint('message_id', 'variant_index', name='uq_chat_answers_message_id_variant_index'),
    )
    op.create_index('ix_chat_answers_message_id_variant_index', 'chat_answers', ['message_id', 'variant_index'], unique=False)

    # ── move the assistant rows across, keeping their ids ─────────────────────
    question = _neighbour("user")
    op.execute(
        sa.insert(answers).from_select(
            [
                "id", "message_id", "variant_index", "content", "model_name",
                "stopped", "retrieved_chunks_json", "created_at", "updated_at",
            ],
            sa.select(
                messages.c.id,
                question,
                sa.literal(1),
                messages.c.content,
                messages.c.model_name,
                messages.c.stopped,
                messages.c.retrieved_chunks_json,
                messages.c.created_at,
                messages.c.updated_at,
            ).where(messages.c.role == "assistant", question.is_not(None)),
        )
    )

    # ── citations and the ledger follow the id they already hold ──────────────
    op.drop_index('ix_chat_citations_message_id_ordinal', table_name='chat_citations')
    op.drop_constraint('uq_chat_citations_message_id_ordinal', 'chat_citations', type_='unique')
    op.drop_constraint(op.f('fk_chat_citations_message_id_chat_messages'), 'chat_citations', type_='foreignkey')
    op.alter_column('chat_citations', 'message_id', new_column_name='answer_id')
    op.create_foreign_key(op.f('fk_chat_citations_answer_id_chat_answers'), 'chat_citations', 'chat_answers', ['answer_id'], ['id'], ondelete='CASCADE')
    op.create_unique_constraint('uq_chat_citations_answer_id_ordinal', 'chat_citations', ['answer_id', 'ordinal'])
    op.create_index('ix_chat_citations_answer_id_ordinal', 'chat_citations', ['answer_id', 'ordinal'], unique=False)

    op.drop_constraint(op.f('fk_llm_calls_message_id_chat_messages'), 'llm_calls', type_='foreignkey')
    op.alter_column('llm_calls', 'message_id', new_column_name='answer_id')
    op.create_foreign_key(op.f('fk_llm_calls_answer_id_chat_answers'), 'llm_calls', 'chat_answers', ['answer_id'], ['id'], ondelete='SET NULL')

    # ── the tree, while the assistant rows are still here to read ─────────────
    op.add_column('chat_messages', sa.Column('parent_answer_id', sa.Uuid(), nullable=True))
    op.add_column('chat_messages', sa.Column('depth', sa.Integer(), nullable=True))
    op.add_column('chat_sessions', sa.Column('active_answer_id', sa.Uuid(), nullable=True))

    # Depth counts the questions up to and including this one. Not `(position + 1) / 2`:
    # a run that failed leaves a question with no answer, and the formula drifts from
    # there on.
    earlier = messages.alias("earlier")
    depth = (
        sa.select(sa.func.count())
        .select_from(earlier)
        .where(
            earlier.c.session_id == messages.c.session_id,
            earlier.c.role == "user",
            earlier.c.position <= messages.c.position,
        )
        .scalar_subquery()
    )
    op.execute(
        sa.update(messages)
        .where(messages.c.role == "user")
        .values(depth=depth, parent_answer_id=_neighbour("assistant"))
    )

    last_answer = (
        sa.select(messages.c.id)
        .where(messages.c.session_id == sessions.c.id, messages.c.role == "assistant")
        .order_by(messages.c.position.desc())
        .limit(1)
        .scalar_subquery()
    )
    op.execute(sa.update(sessions).values(active_answer_id=last_answer))

    op.execute(sa.delete(messages).where(messages.c.role == "assistant"))

    # ── and now the old shape can go ──────────────────────────────────────────
    op.alter_column('chat_messages', 'depth', nullable=False)
    op.create_foreign_key(op.f('fk_chat_messages_parent_answer_id_chat_answers'), 'chat_messages', 'chat_answers', ['parent_answer_id'], ['id'], ondelete='CASCADE')
    op.create_foreign_key(op.f('fk_chat_sessions_active_answer_id_chat_answers'), 'chat_sessions', 'chat_answers', ['active_answer_id'], ['id'], ondelete='SET NULL')
    op.create_check_constraint(op.f('ck_chat_messages_depth_starts_at_one'), 'chat_messages', 'depth >= 1')
    op.create_index('ix_chat_messages_session_id_depth', 'chat_messages', ['session_id', 'depth'], unique=False)
    op.create_index('ix_chat_messages_parent_answer_id', 'chat_messages', ['parent_answer_id'], unique=False)

    op.drop_constraint(op.f('ck_chat_messages_position_starts_at_one'), 'chat_messages', type_='check')
    op.drop_constraint('uq_chat_messages_session_id_position', 'chat_messages', type_='unique')
    op.drop_index('ix_chat_messages_session_id_position', table_name='chat_messages')
    op.drop_column('chat_messages', 'position')
    op.drop_column('chat_messages', 'role')
    op.drop_column('chat_messages', 'model_name')
    op.drop_column('chat_messages', 'stopped')
    op.drop_column('chat_messages', 'retrieved_chunks_json')


def downgrade() -> None:
    """Downgrade schema. Lossy: only the active branch survives — see the module docstring."""
    op.add_column('chat_messages', sa.Column('position', sa.Integer(), nullable=True))
    op.add_column('chat_messages', sa.Column('role', sa.String(length=16), nullable=True))
    op.add_column('chat_messages', sa.Column('model_name', sa.String(length=100), nullable=True))
    op.add_column('chat_messages', sa.Column('stopped', sa.Boolean(), nullable=True))
    op.add_column('chat_messages', sa.Column('retrieved_chunks_json', JSON_LIST, nullable=True))
    op.execute(sa.update(messages).values(role="user", stopped=False, position=messages.c.depth * 2 - 1))

    # Walk the active branch back up from each session's pointer, writing the answers
    # of that path — and only that path — back as assistant rows.
    op.execute(
        sa.text(
            """
            WITH RECURSIVE branch(answer_id, message_id) AS (
                SELECT s.active_answer_id, a.message_id
                  FROM chat_sessions s JOIN chat_answers a ON a.id = s.active_answer_id
                 WHERE s.active_answer_id IS NOT NULL
                UNION ALL
                SELECT a.id, a.message_id
                  FROM branch b
                  JOIN chat_messages m ON m.id = b.message_id
                  JOIN chat_answers a ON a.id = m.parent_answer_id
            )
            INSERT INTO chat_messages
                (id, session_id, role, position, content, model_name, stopped,
                 retrieved_chunks_json, depth, created_at, updated_at)
            SELECT a.id, m.session_id, 'assistant', m.depth * 2, a.content, a.model_name,
                   a.stopped, a.retrieved_chunks_json, m.depth, a.created_at, a.updated_at
              FROM branch b
              JOIN chat_answers a ON a.id = b.answer_id
              JOIN chat_messages m ON m.id = a.message_id
            """
        )
    )
    # Questions off the active branch have no answer to sit after; drop them so the
    # flat transcript reads as one conversation again.
    op.execute(
        sa.text(
            """
            DELETE FROM chat_messages m
             WHERE m.role = 'user'
               AND NOT EXISTS (SELECT 1 FROM chat_messages a
                                WHERE a.session_id = m.session_id
                                  AND a.role = 'assistant'
                                  AND a.position = m.position + 1)
               AND EXISTS (SELECT 1 FROM chat_messages o
                            WHERE o.session_id = m.session_id AND o.position > m.position)
            """
        )
    )

    op.drop_index('ix_chat_messages_parent_answer_id', table_name='chat_messages')
    op.drop_index('ix_chat_messages_session_id_depth', table_name='chat_messages')
    op.drop_constraint(op.f('ck_chat_messages_depth_starts_at_one'), 'chat_messages', type_='check')
    op.drop_constraint(op.f('fk_chat_sessions_active_answer_id_chat_answers'), 'chat_sessions', type_='foreignkey')
    op.drop_constraint(op.f('fk_chat_messages_parent_answer_id_chat_answers'), 'chat_messages', type_='foreignkey')
    op.drop_column('chat_sessions', 'active_answer_id')
    op.drop_column('chat_messages', 'parent_answer_id')
    op.drop_column('chat_messages', 'depth')
    op.alter_column('chat_messages', 'position', nullable=False)
    op.alter_column('chat_messages', 'role', nullable=False)
    op.alter_column('chat_messages', 'stopped', nullable=False)
    op.create_index('ix_chat_messages_session_id_position', 'chat_messages', ['session_id', 'position'], unique=False)
    op.create_unique_constraint('uq_chat_messages_session_id_position', 'chat_messages', ['session_id', 'position'])
    op.create_check_constraint(op.f('ck_chat_messages_position_starts_at_one'), 'chat_messages', 'position >= 1')

    op.drop_constraint(op.f('fk_llm_calls_answer_id_chat_answers'), 'llm_calls', type_='foreignkey')
    op.alter_column('llm_calls', 'answer_id', new_column_name='message_id')
    op.create_foreign_key(op.f('fk_llm_calls_message_id_chat_messages'), 'llm_calls', 'chat_messages', ['message_id'], ['id'], ondelete='SET NULL')

    op.drop_index('ix_chat_citations_answer_id_ordinal', table_name='chat_citations')
    op.drop_constraint('uq_chat_citations_answer_id_ordinal', 'chat_citations', type_='unique')
    op.drop_constraint(op.f('fk_chat_citations_answer_id_chat_answers'), 'chat_citations', type_='foreignkey')
    op.alter_column('chat_citations', 'answer_id', new_column_name='message_id')
    op.create_foreign_key(op.f('fk_chat_citations_message_id_chat_messages'), 'chat_citations', 'chat_messages', ['message_id'], ['id'], ondelete='CASCADE')
    op.create_unique_constraint('uq_chat_citations_message_id_ordinal', 'chat_citations', ['message_id', 'ordinal'])
    op.create_index('ix_chat_citations_message_id_ordinal', 'chat_citations', ['message_id', 'ordinal'], unique=False)

    op.drop_index('ix_chat_answers_message_id_variant_index', table_name='chat_answers')
    op.drop_table('chat_answers')
