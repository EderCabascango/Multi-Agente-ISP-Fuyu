"""Zona horaria y país por tenant (P0b).

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-25
"""
import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Todos los ISP existentes están en Ecuador (los valores por defecto).
    op.add_column("tenants", sa.Column("zona_horaria", sa.String(64), nullable=False, server_default="America/Guayaquil"))
    op.add_column("tenants", sa.Column("pais", sa.String(2), nullable=False, server_default="EC"))


def downgrade() -> None:
    op.drop_column("tenants", "pais")
    op.drop_column("tenants", "zona_horaria")
