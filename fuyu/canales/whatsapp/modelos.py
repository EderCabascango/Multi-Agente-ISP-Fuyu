"""Historial de conversaciones de WhatsApp (propiedad del canal, no de ningún agente)."""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from fuyu.nucleo.db import Base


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
