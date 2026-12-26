"""add support_tickets table

Revision ID: f7a1c9d2e3b4
Revises: d4e8f2a1b6c9
Create Date: 2026-12-26 18:00:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = 'f7a1c9d2e3b4'
down_revision: Union[str, None] = 'd4e8f2a1b6c9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'support_tickets',
        sa.Column('id', sa.String(length=36), primary_key=True),
        sa.Column('merchant_id', sa.String(length=36), sa.ForeignKey('merchants.id'), nullable=False),
        sa.Column('user_id', sa.String(length=36), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('agent_id', sa.String(length=36), sa.ForeignKey('agents.id'), nullable=True),
        sa.Column('order_id', sa.String(length=36), sa.ForeignKey('orders.id'), nullable=True),
        sa.Column('subject', sa.String(length=255), nullable=True),
        sa.Column('message', sa.Text(), nullable=False),
        sa.Column('intent', sa.String(length=50), nullable=False, server_default='unknown'),
        sa.Column('source_action', sa.String(length=20), nullable=False, server_default='ESCALATE'),
        sa.Column('priority', sa.String(length=10), nullable=False, server_default='normal'),
        sa.Column('status', sa.String(length=20), nullable=False, server_default='open'),
        sa.Column('policy_reason', sa.Text(), nullable=True),
        sa.Column('intent_confidence', sa.Numeric(precision=5, scale=4), nullable=True),
        sa.Column('resolution_note', sa.Text(), nullable=True),
        sa.Column('resolved_by_user_id', sa.String(length=36), sa.ForeignKey('users.id'), nullable=True),
        sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('details', postgresql.JSONB(), nullable=False, server_default='{}'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.alter_column('support_tickets', 'details', server_default=None)
    op.create_index('ix_support_tickets_merchant_status', 'support_tickets', ['merchant_id', 'status'])
    op.create_index('ix_support_tickets_user', 'support_tickets', ['user_id'])


def downgrade() -> None:
    op.drop_index('ix_support_tickets_user', table_name='support_tickets')
    op.drop_index('ix_support_tickets_merchant_status', table_name='support_tickets')
    op.drop_table('support_tickets')
