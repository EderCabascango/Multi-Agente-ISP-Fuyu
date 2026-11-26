"""Registro de auditoría de cada herramienta que un agente intentó ejecutar."""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from fuyu.nucleo.db import Base, PorTenant

RESULTADOS = ("ok", "error", "denegado")


class LlamadaHerramienta(PorTenant, Base):
    __tablename__ = "llamadas_herramienta"
    __table_args__ = (Index("ix_llamadas_tenant_creado", "tenant_id", "creado"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    contacto_id: Mapped[int | None] = mapped_column(ForeignKey("contactos.id", ondelete="SET NULL"))
    agente: Mapped[str] = mapped_column(String(30))
    # A quién se refería la acción y con qué nivel de verificación se hizo (auditoría por conversación).
    cliente_id: Mapped[int | None] = mapped_column(Integer)
    nivel: Mapped[str | None] = mapped_column(String(10))
    herramienta: Mapped[str] = mapped_column(String(60))
    conversacion: Mapped[str] = mapped_column(String(64), index=True)
    argumentos: Mapped[dict] = mapped_column(JSONB, default=dict)
    resultado: Mapped[str] = mapped_column(String(10))
    codigo: Mapped[str | None] = mapped_column(String(40))
    detalle: Mapped[str | None] = mapped_column(Text)
    duracion_ms: Mapped[int] = mapped_column(Integer, default=0)
    creado: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
