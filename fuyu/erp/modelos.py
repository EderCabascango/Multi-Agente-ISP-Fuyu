"""Eventos que el ERP envió a la plataforma (para no procesar dos veces un reenvío)."""

from datetime import datetime

from sqlalchemy import DateTime, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from fuyu.nucleo.db import Base, PorTenant

# Qué pasó con el aviso al cliente.
RESULTADOS = ("notificado", "notificado_plantilla", "sin_ventana", "sin_contacto", "sin_aviso", "error")


class EventoRecibido(PorTenant, Base):
    __tablename__ = "eventos_erp"
    __table_args__ = (UniqueConstraint("tenant_id", "evento_id", name="uq_eventos_erp_tenant_evento"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    evento_id: Mapped[str] = mapped_column(String(80))
    tipo: Mapped[str] = mapped_column(String(40))
    cliente_id: Mapped[int | None]
    resultado: Mapped[str | None] = mapped_column(String(20))
    recibido: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
