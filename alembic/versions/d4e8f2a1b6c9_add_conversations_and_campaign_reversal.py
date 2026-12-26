"""add conversations table and campaign reversal columns

Revision ID: d4e8f2a1b6c9
Revises: c3f7a1d9b2e4
Create Date: 2026-09-01 13:05:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = 'd4e8f2a1b6c9'
down_revision: Union[str, None] = 'c3f7a1d9b2e4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'conversations',
        sa.Column('id', sa.String(length=36), primary_key=True),
        sa.Column('agent_id', sa.String(length=36), sa.ForeignKey('agents.id'), nullable=False),
        sa.Column('user_id', sa.String(length=36), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('messages', postgresql.JSONB(), nullable=False, server_default='[]'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.alter_column('conversations', 'messages', server_default=None)
    op.create_index('ix_conversations_agent_user', 'conversations', ['agent_id', 'user_id'])

    op.add_column('campaigns', sa.Column('shopify_discount_id', sa.String(length=255), nullable=True))
    op.add_column('campaigns', sa.Column('reversed_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('campaigns', 'reversed_at')
    op.drop_column('campaigns', 'shopify_discount_id')

    op.drop_index('ix_conversations_agent_user', table_name='conversations')
    op.drop_table('conversations')
