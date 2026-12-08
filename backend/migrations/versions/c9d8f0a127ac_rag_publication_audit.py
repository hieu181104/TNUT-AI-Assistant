"""Add immutable Admin audit for Web document publication.

Revision ID: c9d8f0a127ac
Revises: b7a6c2d91e40
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = 'c9d8f0a127ac'
down_revision = 'b7a6c2d91e40'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('rag_publication_decisions',
        sa.Column('id', UUID(as_uuid=True), primary_key=True, server_default=sa.text('gen_random_uuid()')),
        sa.Column('document_id', UUID(as_uuid=True), sa.ForeignKey('documents.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('approved_by', UUID(as_uuid=True), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('action', sa.String(20), nullable=False),
        sa.Column('reviewer_note', sa.Text(), nullable=False),
        sa.Column('scope_type', sa.String(20), nullable=True),
        sa.Column('previous_document_id', UUID(as_uuid=True), sa.ForeignKey('documents.id', ondelete='RESTRICT'), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("action IN ('publish','withdraw')", name='ck_rag_decision_action'),
    )
    op.create_index('ix_rag_decisions_doc_created', 'rag_publication_decisions', ['document_id','created_at'])


def downgrade():
    op.drop_index('ix_rag_decisions_doc_created', table_name='rag_publication_decisions')
    op.drop_table('rag_publication_decisions')
