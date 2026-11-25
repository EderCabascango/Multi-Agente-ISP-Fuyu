"""Asistente interno: turnos de conversación con citas y valoración.

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-24
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "asistente_turnos",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("tenant_id", sa.Integer, sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("usuario_id", sa.Integer, nullable=False),
        sa.Column("rol", sa.String(40), nullable=False),
        sa.Column("sesion", sa.String(64), nullable=False),
        sa.Column("pregunta", sa.Text, nullable=False),
        sa.Column("respuesta", sa.Text, nullable=False),
        sa.Column("fuentes", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("valoracion", sa.SmallInteger),
        sa.Column("comentario", sa.String(500)),
        sa.Column("creado", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("valoracion IN (1, -1)", name="ck_asistente_valoracion"),
    )
    op.create_index("ix_asistente_turnos_tenant_id", "asistente_turnos", ["tenant_id"])
    op.create_index("ix_asistente_sesion", "asistente_turnos", ["tenant_id", "usuario_id", "sesion", "id"])


def downgrade() -> None:
    op.drop_table("asistente_turnos")
