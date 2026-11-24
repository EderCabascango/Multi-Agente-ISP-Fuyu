"""Multi-tenant: tenants, claves de API, contactos genéricos y tenant_id en todas las tablas.

Los datos existentes pasan a un primer tenant, 'fuyu', con el módulo de ventas habilitado.
Los teléfonos, nombres y el modo bot/humano de los leads se mueven a `contactos`; los mensajes
cuelgan del contacto y ya no del lead. No es reversible.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-24
"""
import secrets

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

TABLAS_CON_TENANT = ("horarios_base", "bloqueos", "citas")


def _tenant_fk():
    return sa.ForeignKey("tenants.id", ondelete="CASCADE")


def upgrade() -> None:
    op.create_table(
        "tenants",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("slug", sa.String(40), nullable=False, unique=True),
        sa.Column("nombre", sa.String(120), nullable=False),
        sa.Column("activo", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("agentes", ARRAY(sa.String(30)), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("ics_token", sa.String(64), nullable=False, unique=True),
        sa.Column("whatsapp_phone_number_id", sa.String(32), unique=True),
        sa.Column("whatsapp_token_cifrado", sa.Text),
        sa.Column("creado", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("actualizado", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "claves_api",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("tenant_id", sa.Integer, _tenant_fk(), nullable=False),
        sa.Column("nombre", sa.String(80), nullable=False),
        sa.Column("prefijo", sa.String(12), nullable=False),
        sa.Column("hash", sa.String(64), nullable=False, unique=True),
        sa.Column("creada", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("revocada", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_claves_api_tenant_id", "claves_api", ["tenant_id"])

    tenants = sa.table(
        "tenants", sa.column("slug"), sa.column("nombre"), sa.column("agentes", ARRAY(sa.String)), sa.column("ics_token")
    )
    op.bulk_insert(
        tenants, [{"slug": "fuyu", "nombre": "Fuyu", "agentes": ["ventas"], "ics_token": secrets.token_urlsafe(32)}]
    )
    fuyu = "(SELECT id FROM tenants WHERE slug = 'fuyu')"

    op.create_table(
        "contactos",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("tenant_id", sa.Integer, _tenant_fk(), nullable=False),
        sa.Column("telefono", sa.String(20), nullable=False),
        sa.Column("nombre", sa.String(120)),
        sa.Column("modo", sa.String(10), nullable=False, server_default="bot"),
        sa.Column("ultimo_mensaje_entrante", sa.DateTime(timezone=True)),
        sa.Column("creado", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("actualizado", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "telefono", name="uq_contactos_tenant_telefono"),
        sa.CheckConstraint("modo IN ('bot', 'humano')", name="ck_contactos_modo"),
    )
    op.create_index("ix_contactos_tenant_id", "contactos", ["tenant_id"])
    op.execute(
        f"""
        INSERT INTO contactos (tenant_id, telefono, nombre, modo, ultimo_mensaje_entrante, creado, actualizado)
        SELECT {fuyu}, telefono, nombre, modo, ultimo_mensaje_entrante, creado, actualizado FROM leads
        """
    )

    # leads: pasan a colgar de un contacto
    op.add_column("leads", sa.Column("tenant_id", sa.Integer, _tenant_fk()))
    op.add_column("leads", sa.Column("contacto_id", sa.Integer, sa.ForeignKey("contactos.id", ondelete="CASCADE")))
    op.execute(
        f"""
        UPDATE leads SET tenant_id = {fuyu},
          contacto_id = (SELECT c.id FROM contactos c WHERE c.telefono = leads.telefono AND c.tenant_id = {fuyu})
        """
    )
    op.alter_column("leads", "tenant_id", nullable=False)
    op.alter_column("leads", "contacto_id", nullable=False)
    op.create_index("ix_leads_tenant_id", "leads", ["tenant_id"])
    op.create_unique_constraint("uq_leads_contacto", "leads", ["contacto_id"])
    op.execute("ALTER TABLE leads DROP CONSTRAINT IF EXISTS ck_leads_modo")
    for col in ("telefono", "nombre", "modo", "ultimo_mensaje_entrante"):
        op.drop_column("leads", col)

    # mensajes: del lead al contacto
    op.add_column("mensajes", sa.Column("tenant_id", sa.Integer, _tenant_fk()))
    op.add_column("mensajes", sa.Column("contacto_id", sa.Integer, sa.ForeignKey("contactos.id", ondelete="CASCADE")))
    op.execute(
        """
        UPDATE mensajes SET tenant_id = l.tenant_id, contacto_id = l.contacto_id
        FROM leads l WHERE l.id = mensajes.lead_id
        """
    )
    op.alter_column("mensajes", "tenant_id", nullable=False)
    op.alter_column("mensajes", "contacto_id", nullable=False)
    op.drop_column("mensajes", "lead_id")
    op.create_index("ix_mensajes_tenant_id", "mensajes", ["tenant_id"])
    op.create_index("ix_mensajes_contacto_creado", "mensajes", ["contacto_id", "creado"])

    for tabla in TABLAS_CON_TENANT:
        op.add_column(tabla, sa.Column("tenant_id", sa.Integer, _tenant_fk()))
        op.execute(f"UPDATE {tabla} SET tenant_id = {fuyu}")
        op.alter_column(tabla, "tenant_id", nullable=False)
        op.create_index(f"ix_{tabla}_tenant_id", tabla, ["tenant_id"])

    # El anti-solape ahora es por tenant: dos ISPs distintos pueden tener citas a la misma hora.
    op.execute("ALTER TABLE citas DROP CONSTRAINT citas_sin_solape")
    op.execute(
        """
        ALTER TABLE citas ADD CONSTRAINT citas_sin_solape
        EXCLUDE USING gist (tenant_id WITH =, tstzrange(inicio, fin, '[)') WITH &&)
        WHERE (estado <> 'cancelada')
        """
    )


def downgrade() -> None:
    raise NotImplementedError("0003 (multi-tenant) no es reversible: restaure desde un respaldo")
