"""Base de conocimiento: documentos versionados y fragmentos con embeddings (pgvector).

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-24
"""
import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "documentos",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("tenant_id", sa.Integer, sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("nombre", sa.String(200), nullable=False),
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
        sa.Column("activo", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("tipo", sa.String(10), nullable=False),
        sa.Column("hash_contenido", sa.String(64), nullable=False),
        sa.Column("paginas", sa.Integer),
        sa.Column("fragmentos", sa.Integer, nullable=False, server_default="0"),
        sa.Column("creado", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("desactivado", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("tenant_id", "nombre", "version", name="uq_documentos_version"),
    )
    op.create_index("ix_documentos_tenant_id", "documentos", ["tenant_id"])
    op.create_table(
        "fragmentos",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("tenant_id", sa.Integer, sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("documento_id", sa.Integer, sa.ForeignKey("documentos.id", ondelete="CASCADE"), nullable=False),
        sa.Column("pagina", sa.Integer),
        sa.Column("orden", sa.Integer, nullable=False),
        sa.Column("texto", sa.Text, nullable=False),
        sa.Column("embedding", Vector(1536), nullable=False),
    )
    op.create_index("ix_fragmentos_tenant_id", "fragmentos", ["tenant_id"])
    op.create_index("ix_fragmentos_documento", "fragmentos", ["documento_id"])
    op.execute("CREATE INDEX ix_fragmentos_embedding ON fragmentos USING hnsw (embedding vector_cosine_ops)")


def downgrade() -> None:
    op.drop_table("fragmentos")
    op.drop_table("documentos")
