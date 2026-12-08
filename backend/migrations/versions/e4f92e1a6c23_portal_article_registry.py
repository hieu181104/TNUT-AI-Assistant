"""
Add Portal article identity + immutable content version registry.
Revision ID: e4f92e1a6c23
Revises: 74f1b20c9d65
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "e4f92e1a6c23"
down_revision = "74f1b20c9d65"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "portal_article_sources",
        sa.Column("section", sa.String(length=2), nullable=False),
        sa.Column("article_id", sa.String(length=25), nullable=False),
        sa.Column("latest_source_url", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("section", "article_id", name="pk_portal_article_sources"),
        sa.CheckConstraint("section IN ('tb', 'hd')", name="ck_portal_sources_section"),
    )
    op.create_table(
        "portal_article_versions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("section", sa.String(length=2), nullable=False),
        sa.Column("article_id", sa.String(length=25), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("file_bytes", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_portal_article_versions"),
        sa.ForeignKeyConstraint(
            ["section", "article_id"],
            ["portal_article_sources.section", "portal_article_sources.article_id"],
            name="fk_portal_versions_article", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"],
                                ondelete="RESTRICT"),
        sa.UniqueConstraint("document_id", name="uq_portal_versions_document"),
        sa.UniqueConstraint("section", "article_id", "version_no",
                            name="uq_portal_versions_sequence"),
        sa.UniqueConstraint("section", "article_id", "sha256",
                            name="uq_portal_versions_content"),
        sa.CheckConstraint("version_no >= 1", name="ck_portal_versions_positive"),
        sa.CheckConstraint("file_bytes > 0", name="ck_portal_versions_bytes"),
    )


def downgrade():
    # Downgrade deletes registry metadata, NOT existing documents/chunks/PDFs.
    op.drop_table("portal_article_versions")
    op.drop_table("portal_article_sources")
