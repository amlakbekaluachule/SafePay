"""Review cases and case actions (case management)

Revision ID: 002_cases
Revises: 001_initial
Create Date: 2026-12-27

Adds the analyst review queue: review_cases (one per flagged
transaction, with the score evidence snapshotted at creation) and
case_actions (the append-only decision audit log).
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '002_cases'
down_revision = '001_initial'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'review_cases',
        sa.Column('id', sa.String(), nullable=False),
        sa.Column('transaction_id', sa.String(), nullable=False),
        sa.Column('prediction_id', sa.String(), nullable=True),
        sa.Column('fraud_probability', sa.Float(), nullable=False),
        sa.Column('model_version', sa.String(), nullable=False, server_default=''),
        sa.Column('status', sa.String(), nullable=False, server_default='open'),
        sa.Column('priority', sa.String(), nullable=False, server_default='medium'),
        sa.Column('assigned_to', sa.String(), nullable=True),
        sa.Column('resolution_note', sa.String(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()')),
        sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['transaction_id'], ['transactions.id']),
        sa.ForeignKeyConstraint(['prediction_id'], ['predictions.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('transaction_id'),
    )
    op.create_index('ix_review_cases_status', 'review_cases', ['status'])
    op.create_index('ix_review_cases_priority', 'review_cases', ['priority'])
    op.create_index('ix_review_cases_assigned_to', 'review_cases', ['assigned_to'])
    op.create_index('idx_case_status_priority', 'review_cases', ['status', 'priority'])

    op.create_table(
        'case_actions',
        sa.Column('id', sa.String(), nullable=False),
        sa.Column('case_id', sa.String(), nullable=False),
        sa.Column('action', sa.String(), nullable=False),
        sa.Column('analyst', sa.String(), nullable=False, server_default='system'),
        sa.Column('note', sa.String(), nullable=True),
        sa.Column('from_status', sa.String(), nullable=True),
        sa.Column('to_status', sa.String(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['case_id'], ['review_cases.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_case_actions_case_id', 'case_actions', ['case_id'])


def downgrade() -> None:
    op.drop_index('ix_case_actions_case_id', table_name='case_actions')
    op.drop_table('case_actions')
    op.drop_index('idx_case_status_priority', table_name='review_cases')
    op.drop_index('ix_review_cases_assigned_to', table_name='review_cases')
    op.drop_index('ix_review_cases_priority', table_name='review_cases')
    op.drop_index('ix_review_cases_status', table_name='review_cases')
    op.drop_table('review_cases')
