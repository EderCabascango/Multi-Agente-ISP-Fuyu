"""Verificación de identidad por niveles: el número de WhatsApp es el canal, no la identidad.

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-25
"""
import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

ESTADOS_ANTES = "('pendiente_confirmacion', 'registrado', 'incompleto', 'bloqueado', 'repetido', 'descartado')"
ESTADOS_AHORA = ("('pendiente_confirmacion', 'registrado', 'incompleto', 'bloqueado', 'repetido', 'descartado', "
                 "'esperando_verificacion')")


def upgrade() -> None:
    op.create_table(
        "verificaciones",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("tenant_id", sa.Integer, sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("contacto_id", sa.Integer, sa.ForeignKey("contactos.id", ondelete="CASCADE"), nullable=False),
        sa.Column("cliente_id", sa.Integer, nullable=False),
        sa.Column("nombre_declarado", sa.String(120)),
        sa.Column("relacion", sa.String(60)),
        sa.Column("coincide_numero", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("numero_en", sa.DateTime(timezone=True)),
        sa.Column("basica_en", sa.DateTime(timezone=True)),
        sa.Column("fuerte_en", sa.DateTime(timezone=True)),
        sa.Column("codigo_hash", sa.String(64)),
        sa.Column("codigo_expira", sa.DateTime(timezone=True)),
        sa.Column("codigo_intentos", sa.Integer, nullable=False, server_default="0"),
        sa.Column("creado", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("actualizado", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "contacto_id", "cliente_id", name="uq_verificaciones_contacto_cliente"),
    )
    op.create_index("ix_verificaciones_tenant_id", "verificaciones", ["tenant_id"])
    op.create_index("ix_verificaciones_contacto", "verificaciones", ["contacto_id", "actualizado"])

    op.add_column("contactos", sa.Column("verif_fallos", sa.Integer, nullable=False, server_default="0"))
    op.add_column("contactos", sa.Column("verif_bloqueado_hasta", sa.DateTime(timezone=True)))
    op.add_column("tenants", sa.Column("plantilla_codigo_verificacion", sa.String(100)))
    op.add_column("llamadas_herramienta", sa.Column("cliente_id", sa.Integer))
    op.add_column("llamadas_herramienta", sa.Column("nivel", sa.String(10)))

    op.drop_constraint("ck_comprobantes_estado", "comprobantes", type_="check")
    op.create_check_constraint("ck_comprobantes_estado", "comprobantes", f"estado IN {ESTADOS_AHORA}")


def downgrade() -> None:
    op.execute("DELETE FROM comprobantes WHERE estado = 'esperando_verificacion'")
    op.drop_constraint("ck_comprobantes_estado", "comprobantes", type_="check")
    op.create_check_constraint("ck_comprobantes_estado", "comprobantes", f"estado IN {ESTADOS_ANTES}")
    op.drop_column("llamadas_herramienta", "nivel")
    op.drop_column("llamadas_herramienta", "cliente_id")
    op.drop_column("tenants", "plantilla_codigo_verificacion")
    op.drop_column("contactos", "verif_bloqueado_hasta")
    op.drop_column("contactos", "verif_fallos")
    op.drop_table("verificaciones")
