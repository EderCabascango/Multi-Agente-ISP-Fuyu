"""Conexión al ERP de cada ISP: url y clave de API (cifrada).

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-24
"""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenants", sa.Column("erp_url", sa.String(300)))
    op.add_column("tenants", sa.Column("erp_clave_cifrada", sa.Text))


def downgrade() -> None:
    op.drop_column("tenants", "erp_clave_cifrada")
    op.drop_column("tenants", "erp_url")
