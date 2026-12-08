"""Historical RAG lifecycle and answer-as-of metadata.

Revision ID: f63d91a2b407
Revises: d4f0c2b83711
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = 'f63d91a2b407'
down_revision = 'd4f0c2b83711'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'rag_lifecycle_events',
        sa.Column('id', sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column('document_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('documents.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('action', sa.String(20), nullable=False),
        sa.Column('scope_snapshot', sa.Text(), nullable=True),
        sa.Column('actor_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("action IN ('activate','publish','deactivate','withdraw')",
                           name='ck_rag_lifecycle_action'),
    )
    op.create_index('ix_rag_event_document_date', 'rag_lifecycle_events',
                    ['document_id', 'created_at', 'id'])
    op.add_column('messages', sa.Column('rag_as_of', sa.Date(), nullable=True))
    # Existing Web decisions have trustworthy historical timestamps, but did
    # not store per-rule scope snapshots. Treat that context conservatively.
    op.execute("""INSERT INTO rag_lifecycle_events
        (document_id, action, scope_snapshot, actor_id, created_at)
        SELECT document_id, action,
               CASE WHEN scope_type IS NOT NULL
                    THEN json_build_object('scope_type',scope_type,'rules',json_build_array())::text
                    ELSE NULL END,
               approved_by, created_at
        FROM rag_publication_decisions
        WHERE action IN ('publish','withdraw') ORDER BY created_at, id""")
    # Version replacements implicitly withdraw the previous active Web version.
    op.execute("""INSERT INTO rag_lifecycle_events
        (document_id, action, scope_snapshot, actor_id, created_at)
        SELECT previous_document_id, 'deactivate', NULL, approved_by, created_at
        FROM rag_publication_decisions
        WHERE action='publish' AND previous_document_id IS NOT NULL""")


def downgrade():
    op.drop_column('messages', 'rag_as_of')
    op.drop_index('ix_rag_event_document_date', table_name='rag_lifecycle_events')
    op.drop_table('rag_lifecycle_events')
