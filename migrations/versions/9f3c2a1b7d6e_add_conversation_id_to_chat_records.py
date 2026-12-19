"""add_conversation_id_to_chat_records

Revision ID: 9f3c2a1b7d6e
Revises: 6c7ecfd198b4
Create Date: 2026-12-19 19:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '9f3c2a1b7d6e'
down_revision: Union[str, Sequence[str], None] = '6c7ecfd198b4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'knowledge_chat_records',
        sa.Column('conversation_id', sa.String(length=64), nullable=True),
    )
    op.create_index(
        'ix_knowledge_chat_records_conversation_id',
        'knowledge_chat_records',
        ['conversation_id'],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(
        'ix_knowledge_chat_records_conversation_id',
        table_name='knowledge_chat_records',
    )
    op.drop_column('knowledge_chat_records', 'conversation_id')
