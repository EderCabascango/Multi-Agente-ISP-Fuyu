"""Plantillas HSM de WhatsApp para avisos de pago fuera de la ventana de 24 h.

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-25
"""
import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenants", sa.Column("plantilla_pago_aprobado", sa.String(100)))
    op.add_column("tenants", sa.Column("plantilla_pago_rechazado", sa.String(100)))
    op.add_column("tenants", sa.Column("plantilla_idioma", sa.String(10), nullable=False, server_default="es"))


def downgrade() -> None:
    op.drop_column("tenants", "plantilla_idioma")
    op.drop_column("tenants", "plantilla_pago_rechazado")
    op.drop_column("tenants", "plantilla_pago_aprobado")
