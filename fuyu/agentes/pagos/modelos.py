"""Comprobantes de pago recibidos por WhatsApp: imagen (con retención limitada), datos extraídos y validaciones."""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, LargeBinary, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from fuyu.nucleo.db import Base, PorTenant

ESTADOS = ("pendiente_confirmacion", "registrado", "incompleto", "bloqueado", "repetido", "descartado",
           "esperando_verificacion")  # esperando_verificacion: leído, pero aún no se sabe a nombre de qué cliente es


class Comprobante(PorTenant, Base):
    __tablename__ = "comprobantes"
    __table_args__ = (
        CheckConstraint(
            "estado IN ('pendiente_confirmacion', 'registrado', 'incompleto', 'bloqueado', 'repetido', 'descartado', "
            "'esperando_verificacion')",
            name="ck_comprobantes_estado"),
        Index("ix_comprobantes_tenant_hash", "tenant_id", "hash_imagen"),
        Index("ix_comprobantes_contacto_creado", "contacto_id", "creado"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    contacto_id: Mapped[int] = mapped_column(ForeignKey("contactos.id", ondelete="CASCADE"))
    hash_imagen: Mapped[str] = mapped_column(String(16))  # hash perceptual (dHash) en hexadecimal
    imagen: Mapped[bytes | None] = mapped_column(LargeBinary)  # se borra al vencer `expira`; el resto se conserva
    mime: Mapped[str | None] = mapped_column(String(40))
    extraido: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    validaciones: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    riesgo: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    pago: Mapped[dict | None] = mapped_column(JSONB)  # el PagoIn (sin cliente_id) listo para registrar al confirmar
    estado: Mapped[str] = mapped_column(String(24))
    pago_id: Mapped[int | None] = mapped_column(Integer)  # id del pago en el ERP una vez registrado
    creado: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expira: Mapped[datetime] = mapped_column(DateTime(timezone=True))
