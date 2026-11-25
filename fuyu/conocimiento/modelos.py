"""Base de conocimiento por ISP: documentos versionados y sus fragmentos con embedding (pgvector)."""

from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from fuyu.nucleo.db import Base, PorTenant

DIMENSIONES = 1536


class Documento(PorTenant, Base):
    __tablename__ = "documentos"
    __table_args__ = (UniqueConstraint("tenant_id", "nombre", "version", name="uq_documentos_version"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(200))
    version: Mapped[int] = mapped_column(Integer, default=1)
    activo: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    tipo: Mapped[str] = mapped_column(String(10))  # pdf | md | txt
    hash_contenido: Mapped[str] = mapped_column(String(64))
    paginas: Mapped[int | None] = mapped_column(Integer)
    fragmentos: Mapped[int] = mapped_column(Integer, default=0)
    creado: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    desactivado: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Fragmento(PorTenant, Base):
    __tablename__ = "fragmentos"
    __table_args__ = (Index("ix_fragmentos_documento", "documento_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    documento_id: Mapped[int] = mapped_column(ForeignKey("documentos.id", ondelete="CASCADE"))
    pagina: Mapped[int | None] = mapped_column(Integer)
    orden: Mapped[int] = mapped_column(Integer)
    texto: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Vector(DIMENSIONES))
