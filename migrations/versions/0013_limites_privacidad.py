"""Consumo del LLM por ISP, límite mensual, aviso de privacidad y aviso de traspaso a humano.

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-24
"""
import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenants", sa.Column("limite_tokens_mes", sa.BigInteger))
    op.add_column("tenants", sa.Column("politica_privacidad_url", sa.String(300)))
    op.add_column("tenants", sa.Column("traspaso_webhook_url", sa.String(300)))
    op.add_column("contactos", sa.Column("aviso_privacidad_en", sa.DateTime(timezone=True)))
    op.create_table(
        "uso_llm",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("tenant_id", sa.Integer, sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("periodo", sa.String(7), nullable=False),
        sa.Column("tokens_entrada", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("tokens_salida", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("llamadas", sa.Integer, nullable=False, server_default="0"),
        sa.Column("mensajes", sa.Integer, nullable=False, server_default="0"),
        sa.UniqueConstraint("tenant_id", "periodo", name="uq_uso_llm_tenant_periodo"),
    )
    op.create_index("ix_uso_llm_tenant_id", "uso_llm", ["tenant_id"])


def downgrade() -> None:
    op.drop_table("uso_llm")
    op.drop_column("contactos", "aviso_privacidad_en")
    op.drop_column("tenants", "traspaso_webhook_url")
    op.drop_column("tenants", "politica_privacidad_url")
    op.drop_column("tenants", "limite_tokens_mes")
