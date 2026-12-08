"""Portal HTML/Office immutable version registry.

Revision ID: a28c0f753b10
Revises: f63d91a2b407
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
revision='a28c0f753b10'
down_revision='f63d91a2b407'
branch_labels=None
depends_on=None

def upgrade():
    op.create_table('portal_extra_versions',
        sa.Column('id',postgresql.UUID(as_uuid=True),primary_key=True),
        sa.Column('section',sa.String(2),nullable=False),
        sa.Column('article_id',sa.String(25),nullable=False),
        sa.Column('kind',sa.String(8),nullable=False),
        sa.Column('version_no',sa.Integer(),nullable=False),
        sa.Column('document_id',postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('documents.id',ondelete='RESTRICT'),nullable=False,unique=True),
        sa.Column('sha256',sa.String(64),nullable=False),
        sa.Column('file_bytes',sa.Integer(),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),server_default=sa.func.now()),
        sa.UniqueConstraint('section','article_id','kind','version_no',name='uq_portal_extra_version'),
        sa.UniqueConstraint('section','article_id','kind','sha256',name='uq_portal_extra_digest'),
        sa.CheckConstraint("kind IN ('html','docx','pptx')",name='ck_portal_extra_kind'),
        sa.CheckConstraint('file_bytes > 0',name='ck_portal_extra_size'))

def downgrade():
    op.drop_table('portal_extra_versions')
