"""Marca de mensaje entrante procesado (reintentos seguros de la cola).

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-24
"""
import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Los mensajes que ya existen se dan por procesados.
    op.add_column("mensajes", sa.Column("procesado", sa.Boolean, nullable=False, server_default=sa.text("true")))


def downgrade() -> None:
    op.drop_column("mensajes", "procesado")
