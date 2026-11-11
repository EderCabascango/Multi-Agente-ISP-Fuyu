from datetime import datetime, time

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Time,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

ETAPAS = ("nuevo", "calificado", "cita_agendada", "cliente", "descartado")
MODOS = ("bot", "humano")
MODALIDADES = ("virtual", "presencial")
ESTADOS_CITA = ("pendiente", "confirmada", "cancelada", "realizada", "no_asistio")


def _en(columna: str, valores: tuple[str, ...]) -> str:
    return f"{columna} IN ({', '.join(repr(v) for v in valores)})"


class HorarioBase(Base):
    """Disponibilidad semanal, en hora local. dia_semana: 0 = lunes ... 6 = domingo."""

    __tablename__ = "horarios_base"
    __table_args__ = (
        CheckConstraint("dia_semana BETWEEN 0 AND 6", name="ck_horarios_base_dia"),
        CheckConstraint("hora_fin > hora_inicio", name="ck_horarios_base_rango"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    dia_semana: Mapped[int] = mapped_column(Integer)
    hora_inicio: Mapped[time] = mapped_column(Time)
    hora_fin: Mapped[time] = mapped_column(Time)


class Bloqueo(Base):
    __tablename__ = "bloqueos"
    __table_args__ = (CheckConstraint("fin > inicio", name="ck_bloqueos_rango"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    inicio: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    fin: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    motivo: Mapped[str | None] = mapped_column(String(200))


class Lead(Base):
    __tablename__ = "leads"
    __table_args__ = (
        CheckConstraint(_en("etapa", ETAPAS), name="ck_leads_etapa"),
        CheckConstraint(_en("modo", MODOS), name="ck_leads_modo"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    telefono: Mapped[str] = mapped_column(String(20), unique=True)
    nombre: Mapped[str | None] = mapped_column(String(120))
    ciudad: Mapped[str | None] = mapped_column(String(120))
    rubro: Mapped[str | None] = mapped_column(String(200))
    problema: Mapped[str | None] = mapped_column(Text)
    etapa: Mapped[str] = mapped_column(String(20), default="nuevo", server_default="nuevo")
    modo: Mapped[str] = mapped_column(String(10), default="bot", server_default="bot")
    # Para la ventana de 24 h de WhatsApp (Fase 6).
    ultimo_mensaje_entrante: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    creado: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    actualizado: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    citas: Mapped[list["Cita"]] = relationship(back_populates="lead")


class Mensaje(Base):
    """Historial de la conversación. wa_message_id único = deduplicación de los reenvíos de Meta."""

    __tablename__ = "mensajes"
    __table_args__ = (
        CheckConstraint("direccion IN ('entrante', 'saliente')", name="ck_mensajes_direccion"),
        Index("ix_mensajes_lead_creado", "lead_id", "creado"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"))
    direccion: Mapped[str] = mapped_column(String(10))
    wa_message_id: Mapped[str | None] = mapped_column(String(128), unique=True)
    tipo: Mapped[str] = mapped_column(String(20))
    texto: Mapped[str | None] = mapped_column(Text)
    datos: Mapped[dict | None] = mapped_column(JSONB)
    creado: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Cita(Base):
    """La restricción de exclusión anti-solape vive en la migración 0001 (EXCLUDE USING gist)."""

    __tablename__ = "citas"
    __table_args__ = (
        CheckConstraint("fin > inicio", name="ck_citas_rango"),
        CheckConstraint(_en("modalidad", MODALIDADES), name="ck_citas_modalidad"),
        CheckConstraint(_en("estado", ESTADOS_CITA), name="ck_citas_estado"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    inicio: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    fin: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    modalidad: Mapped[str] = mapped_column(String(12), default="virtual", server_default="virtual")
    lugar: Mapped[str | None] = mapped_column(String(200))
    link_reunion: Mapped[str | None] = mapped_column(String(300))
    estado: Mapped[str] = mapped_column(String(12), default="pendiente", server_default="pendiente")
    notas: Mapped[str | None] = mapped_column(Text)
    recordatorio_24h_enviado: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    link_enviado: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    creado: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    actualizado: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    lead: Mapped[Lead] = relationship(back_populates="citas")
