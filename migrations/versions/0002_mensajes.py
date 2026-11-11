"""Historial de mensajes de WhatsApp (con deduplicación) y último mensaje del cliente.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-11
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("leads", sa.Column("ultimo_mensaje_entrante", sa.DateTime(timezone=True)))

    op.create_table(
        "mensajes",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("lead_id", sa.Integer, sa.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("direccion", sa.String(10), nullable=False),
        sa.Column("wa_message_id", sa.String(128), unique=True),
        sa.Column("tipo", sa.String(20), nullable=False),
        sa.Column("texto", sa.Text),
        sa.Column("datos", JSONB),
        sa.Column("creado", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("direccion IN ('entrante', 'saliente')", name="ck_mensajes_direccion"),
    )
    op.create_index("ix_mensajes_lead_creado", "mensajes", ["lead_id", "creado"])


def downgrade() -> None:
    op.drop_table("mensajes")
    op.drop_column("leads", "ultimo_mensaje_entrante")
