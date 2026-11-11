"""Calendario propio: horarios base, bloqueos, leads y citas sin solapes.

Revision ID: 0001
Revises:
Create Date: 2026-11-11
"""
import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")

    op.create_table(
        "horarios_base",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("dia_semana", sa.Integer, nullable=False),
        sa.Column("hora_inicio", sa.Time, nullable=False),
        sa.Column("hora_fin", sa.Time, nullable=False),
        sa.CheckConstraint("dia_semana BETWEEN 0 AND 6", name="ck_horarios_base_dia"),
        sa.CheckConstraint("hora_fin > hora_inicio", name="ck_horarios_base_rango"),
    )

    op.create_table(
        "bloqueos",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("inicio", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fin", sa.DateTime(timezone=True), nullable=False),
        sa.Column("motivo", sa.String(200)),
        sa.CheckConstraint("fin > inicio", name="ck_bloqueos_rango"),
    )
    op.create_index("ix_bloqueos_inicio", "bloqueos", ["inicio"])

    op.create_table(
        "leads",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("telefono", sa.String(20), nullable=False, unique=True),
        sa.Column("nombre", sa.String(120)),
        sa.Column("ciudad", sa.String(120)),
        sa.Column("rubro", sa.String(200)),
        sa.Column("problema", sa.Text),
        sa.Column("etapa", sa.String(20), nullable=False, server_default="nuevo"),
        sa.Column("modo", sa.String(10), nullable=False, server_default="bot"),
        sa.Column("creado", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("actualizado", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "etapa IN ('nuevo', 'calificado', 'cita_agendada', 'cliente', 'descartado')", name="ck_leads_etapa"
        ),
        sa.CheckConstraint("modo IN ('bot', 'humano')", name="ck_leads_modo"),
    )

    op.create_table(
        "citas",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("lead_id", sa.Integer, sa.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("inicio", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fin", sa.DateTime(timezone=True), nullable=False),
        sa.Column("modalidad", sa.String(12), nullable=False, server_default="virtual"),
        sa.Column("lugar", sa.String(200)),
        sa.Column("link_reunion", sa.String(300)),
        sa.Column("estado", sa.String(12), nullable=False, server_default="pendiente"),
        sa.Column("notas", sa.Text),
        sa.Column("recordatorio_24h_enviado", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("link_enviado", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("creado", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("actualizado", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("fin > inicio", name="ck_citas_rango"),
        sa.CheckConstraint("modalidad IN ('virtual', 'presencial')", name="ck_citas_modalidad"),
        sa.CheckConstraint(
            "estado IN ('pendiente', 'confirmada', 'cancelada', 'realizada', 'no_asistio')", name="ck_citas_estado"
        ),
    )
    op.create_index("ix_citas_lead_id", "citas", ["lead_id"])
    op.create_index("ix_citas_inicio", "citas", ["inicio"])

    # Garantía en la base: dos citas no canceladas nunca se solapan, aunque lleguen a la vez.
    # Rango semiabierto [inicio, fin): una cita que termina a las 10:00 no choca con otra que empieza a las 10:00.
    op.execute(
        """
        ALTER TABLE citas ADD CONSTRAINT citas_sin_solape
        EXCLUDE USING gist (tstzrange(inicio, fin, '[)') WITH &&)
        WHERE (estado <> 'cancelada')
        """
    )


def downgrade() -> None:
    op.drop_table("citas")
    op.drop_table("leads")
    op.drop_table("bloqueos")
    op.drop_table("horarios_base")
