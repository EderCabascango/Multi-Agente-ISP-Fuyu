"""Comprobantes de pago (imagen, datos extraídos y validaciones) y cuentas bancarias del ISP.

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-24
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenants", sa.Column("cuentas_pago", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")))
    op.create_table(
        "comprobantes",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("tenant_id", sa.Integer, sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("contacto_id", sa.Integer, sa.ForeignKey("contactos.id", ondelete="CASCADE"), nullable=False),
        sa.Column("hash_imagen", sa.String(16), nullable=False),
        sa.Column("imagen", sa.LargeBinary),
        sa.Column("mime", sa.String(40)),
        sa.Column("extraido", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("validaciones", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("riesgo", sa.Integer, nullable=False, server_default="0"),
        sa.Column("pago", JSONB),
        sa.Column("estado", sa.String(24), nullable=False),
        sa.Column("pago_id", sa.Integer),
        sa.Column("creado", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expira", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "estado IN ('pendiente_confirmacion', 'registrado', 'incompleto', 'bloqueado', 'repetido', 'descartado')",
            name="ck_comprobantes_estado"),
    )
    op.create_index("ix_comprobantes_tenant_id", "comprobantes", ["tenant_id"])
    op.create_index("ix_comprobantes_tenant_hash", "comprobantes", ["tenant_id", "hash_imagen"])
    op.create_index("ix_comprobantes_contacto_creado", "comprobantes", ["contacto_id", "creado"])


def downgrade() -> None:
    op.drop_table("comprobantes")
    op.drop_column("tenants", "cuentas_pago")
