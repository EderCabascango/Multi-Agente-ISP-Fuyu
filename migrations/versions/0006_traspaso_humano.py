"""Traspaso a humano y agente activo en el contacto.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-24
"""
import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("contactos", sa.Column("traspaso_motivo", sa.String(300)))
    op.add_column("contactos", sa.Column("traspaso_en", sa.DateTime(timezone=True)))
    op.add_column("contactos", sa.Column("agente_activo", sa.String(30)))


def downgrade() -> None:
    op.drop_column("contactos", "agente_activo")
    op.drop_column("contactos", "traspaso_en")
    op.drop_column("contactos", "traspaso_motivo")
