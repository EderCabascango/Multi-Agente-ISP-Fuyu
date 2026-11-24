"""Eventos ERP → plataforma: secreto de firma por ISP y registro para deduplicar reenvíos.

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-24
"""
import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenants", sa.Column("erp_webhook_secreto_cifrado", sa.Text))
    op.create_table(
        "eventos_erp",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("tenant_id", sa.Integer, sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("evento_id", sa.String(80), nullable=False),
        sa.Column("tipo", sa.String(40), nullable=False),
        sa.Column("cliente_id", sa.Integer),
        sa.Column("resultado", sa.String(20)),
        sa.Column("recibido", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "evento_id", name="uq_eventos_erp_tenant_evento"),
    )
    op.create_index("ix_eventos_erp_tenant_id", "eventos_erp", ["tenant_id"])


def downgrade() -> None:
    op.drop_table("eventos_erp")
    op.drop_column("tenants", "erp_webhook_secreto_cifrado")
