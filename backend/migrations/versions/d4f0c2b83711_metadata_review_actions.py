"""Extend existing RAG decision audit to record metadata/scope reviews.

Revision ID: d4f0c2b83711
Revises: c9d8f0a127ac

Does not add any tables; preserves existing publication decisions.
"""
from alembic import op
import sqlalchemy as sa

revision = 'd4f0c2b83711'
down_revision = 'c9d8f0a127ac'
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint('ck_rag_decision_action', 'rag_publication_decisions', type_='check')
    op.create_check_constraint(
        'ck_rag_decision_action', 'rag_publication_decisions',
        "action IN ('publish','withdraw','scope_review','metadata_review')")


def downgrade():
    # Audit history is immutable; never delete review decisions during rollback.
    count = op.get_bind().scalar(sa.text(
        "SELECT count(*) FROM rag_publication_decisions WHERE action IN ('scope_review','metadata_review')"
    ))
    if count:
        raise RuntimeError('Refusing downgrade: metadata review audit records must be retained')
    op.drop_constraint('ck_rag_decision_action', 'rag_publication_decisions', type_='check')
    op.create_check_constraint(
        'ck_rag_decision_action', 'rag_publication_decisions',
        "action IN ('publish','withdraw')")
