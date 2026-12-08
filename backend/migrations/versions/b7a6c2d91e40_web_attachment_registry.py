"""Create version-aware registry for main and admission TNUT web attachments.

Revision ID: b7a6c2d91e40
Revises: e4f92e1a6c23

Additive only: does not change documents, portal_* tables, or worker.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "b7a6c2d91e40"
down_revision = "e4f92e1a6c23"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "web_article_sources",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("article_url", sa.Text(), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name="pk_web_article_sources"),
        sa.UniqueConstraint("source", "article_url", name="uq_web_article_source_url"),
        sa.CheckConstraint("source IN ('main', 'admission')", name="ck_web_source"),
    )
    op.create_table(
        "web_attachments",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("article_source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("file_url", sa.Text(), nullable=False),
        sa.Column("file_name", sa.String(255), nullable=False),
        sa.Column("file_kind", sa.String(8), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name="pk_web_attachments"),
        sa.ForeignKeyConstraint(["article_source_id"], ["web_article_sources.id"],
                                name="fk_web_attachments_article", ondelete="RESTRICT"),
        sa.UniqueConstraint("article_source_id", "file_url", name="uq_web_attachment_url"),
        sa.CheckConstraint("file_kind IN ('pdf', 'docx', 'pptx')", name="ck_web_file_kind"),
    )
    op.create_index("ix_web_attachments_article_id", "web_attachments", ["article_source_id"])
    op.create_table(
        "web_attachment_versions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("attachment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("file_bytes", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name="pk_web_attachment_versions"),
        sa.ForeignKeyConstraint(["attachment_id"], ["web_attachments.id"],
                                name="fk_web_versions_attachment", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"],
                                name="fk_web_versions_document", ondelete="RESTRICT"),
        sa.UniqueConstraint("attachment_id", "version_no", name="uq_web_version_sequence"),
        sa.UniqueConstraint("attachment_id", "sha256", name="uq_web_version_content"),
        sa.CheckConstraint("version_no >= 1", name="ck_web_version_no"),
        sa.CheckConstraint("file_bytes > 0", name="ck_web_version_bytes"),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_web_version_sha256"),
    )
    # A document may legitimately be referenced by multiple URLs/sites.
    op.create_index("ix_web_versions_document_id", "web_attachment_versions", ["document_id"])


def downgrade():
    # Removes registry links only. Never deletes document/chunk rows or files.
    op.drop_index("ix_web_versions_document_id", table_name="web_attachment_versions")
    op.drop_table("web_attachment_versions")
    op.drop_index("ix_web_attachments_article_id", table_name="web_attachments")
    op.drop_table("web_attachments")
    op.drop_table("web_article_sources")
