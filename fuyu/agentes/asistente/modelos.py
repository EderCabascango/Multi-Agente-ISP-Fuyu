"""Turnos del asistente interno: memoria de la sesión, citas de lo respondido y valoración del personal."""

from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, SmallInteger, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from fuyu.nucleo.db import Base, PorTenant


class AsistenteTurno(PorTenant, Base):
    __tablename__ = "asistente_turnos"
    __table_args__ = (Index("ix_asistente_sesion", "tenant_id", "usuario_id", "sesion", "id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    usuario_id: Mapped[int] = mapped_column(Integer)  # id del usuario en el ERP del ISP
    rol: Mapped[str] = mapped_column(String(40))
    sesion: Mapped[str] = mapped_column(String(64))
    pregunta: Mapped[str] = mapped_column(Text)
    respuesta: Mapped[str] = mapped_column(Text)
    fuentes: Mapped[list] = mapped_column(JSONB, default=list)
    valoracion: Mapped[int | None] = mapped_column(SmallInteger)  # 1 útil, -1 no útil
    comentario: Mapped[str | None] = mapped_column(String(500))
    creado: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
