"""add growth campaign and metrics snapshot tables, agent kind

Revision ID: c3f7a1d9b2e4
Revises: 08c1cb478c2d
Create Date: 2026-09-01 05:36:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = 'c3f7a1d9b2e4'
down_revision: Union[str, None] = '08c1cb478c2d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # server_default backfills existing Agent rows as "shopper" -- the only
    # kind that existed before this migration.
    op.add_column(
        'agents',
        sa.Column('kind', sa.String(length=30), nullable=False, server_default='shopper'),
    )
    op.alter_column('agents', 'kind', server_default=None)

    op.create_table(
        'campaigns',
        sa.Column('id', sa.String(length=36), primary_key=True),
        sa.Column('merchant_id', sa.String(length=36), sa.ForeignKey('merchants.id'), nullable=False),
        sa.Column('created_by_agent_id', sa.String(length=36), sa.ForeignKey('agents.id'), nullable=True),
        sa.Column('approved_by_user_id', sa.String(length=36), sa.ForeignKey('users.id'), nullable=True),
        sa.Column('type', sa.String(length=30), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False, server_default='draft'),
        sa.Column('title', sa.String(length=255), nullable=False),
        sa.Column('rationale', sa.Text(), nullable=False),
        sa.Column('target_segment', postgresql.JSONB(), nullable=False, server_default='{}'),
        sa.Column('discount_percent', sa.Numeric(5, 2), nullable=True),
        sa.Column('shopify_discount_code', sa.String(length=255), nullable=True),
        sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('launched_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('failure_reason', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.alter_column('campaigns', 'status', server_default=None)
    op.alter_column('campaigns', 'target_segment', server_default=None)
    op.create_index('ix_campaigns_merchant', 'campaigns', ['merchant_id'])

    op.create_table(
        'metrics_snapshots',
        sa.Column('id', sa.String(length=36), primary_key=True),
        sa.Column('merchant_id', sa.String(length=36), sa.ForeignKey('merchants.id'), nullable=False),
        sa.Column('campaign_id', sa.String(length=36), sa.ForeignKey('campaigns.id'), nullable=True),
        sa.Column('period_start', sa.DateTime(timezone=True), nullable=False),
        sa.Column('period_end', sa.DateTime(timezone=True), nullable=False),
        sa.Column('revenue', sa.Numeric(12, 2), nullable=False),
        sa.Column('order_count', sa.Integer(), nullable=False),
        sa.Column('aov', sa.Numeric(12, 2), nullable=False),
        sa.Column('source', sa.String(length=20), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_metrics_snapshots_merchant', 'metrics_snapshots', ['merchant_id'])


def downgrade() -> None:
    op.drop_index('ix_metrics_snapshots_merchant', table_name='metrics_snapshots')
    op.drop_table('metrics_snapshots')
    op.drop_index('ix_campaigns_merchant', table_name='campaigns')
    op.drop_table('campaigns')
    op.drop_column('agents', 'kind')
