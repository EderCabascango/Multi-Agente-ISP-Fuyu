"""Auditoría del Tool Gateway: una fila por herramienta que un agente intentó ejecutar.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-24
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "llamadas_herramienta",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("tenant_id", sa.Integer, sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("contacto_id", sa.Integer, sa.ForeignKey("contactos.id", ondelete="SET NULL")),
        sa.Column("agente", sa.String(30), nullable=False),
        sa.Column("herramienta", sa.String(60), nullable=False),
        sa.Column("conversacion", sa.String(64), nullable=False),
        sa.Column("argumentos", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("resultado", sa.String(10), nullable=False),
        sa.Column("codigo", sa.String(40)),
        sa.Column("detalle", sa.Text),
        sa.Column("duracion_ms", sa.Integer, nullable=False, server_default="0"),
        sa.Column("creado", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("resultado IN ('ok', 'error', 'denegado')", name="ck_llamadas_resultado"),
    )
    op.create_index("ix_llamadas_herramienta_tenant_id", "llamadas_herramienta", ["tenant_id"])
    op.create_index("ix_llamadas_herramienta_conversacion", "llamadas_herramienta", ["conversacion"])
    op.create_index("ix_llamadas_tenant_creado", "llamadas_herramienta", ["tenant_id", "creado"])


def downgrade() -> None:
    op.drop_table("llamadas_herramienta")
