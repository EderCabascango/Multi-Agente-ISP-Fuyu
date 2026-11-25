"""Historial de conversaciones de WhatsApp (propiedad del canal, no de ningún agente)."""

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from fuyu.nucleo.db import Base, PorTenant


class Mensaje(PorTenant, Base):
    """Historial de la conversación. wa_message_id único = deduplicación de los reenvíos de Meta."""

    __tablename__ = "mensajes"
    __table_args__ = (
        CheckConstraint("direccion IN ('entrante', 'saliente')", name="ck_mensajes_direccion"),
        Index("ix_mensajes_contacto_creado", "contacto_id", "creado"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    contacto_id: Mapped[int] = mapped_column(ForeignKey("contactos.id", ondelete="CASCADE"))
    direccion: Mapped[str] = mapped_column(String(10))
    wa_message_id: Mapped[str | None] = mapped_column(String(128), unique=True)
    tipo: Mapped[str] = mapped_column(String(20))
    texto: Mapped[str | None] = mapped_column(Text)
    datos: Mapped[dict | None] = mapped_column(JSONB)
    # Un entrante se marca procesado cuando el agente ya respondió: si el proceso muere antes, el reintento lo retoma.
    procesado: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    creado: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
