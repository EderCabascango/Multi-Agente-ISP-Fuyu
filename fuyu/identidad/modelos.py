"""Verificación de identidad por conversación (niveles de acceso).

El número de WhatsApp es el canal, no la identidad: quien escribe puede ser el titular o un familiar. Aquí se guarda,
aparte de los mensajes, a qué cliente del ERP se verificó a quien escribe, con qué nivel y qué dijo ser («hijo»).
"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from fuyu.nucleo.db import Base, PorTenant


class Verificacion(PorTenant, Base):
    """Un contacto verificado como alguien que actúa sobre un cliente del ERP.

    - `numero_en`: escribe desde el número registrado del cliente (posible titular, sin cédula). Puede registrar un pago o abrir
      un ticket: no recibe ningún dato. Es lo más débil: un chip reciclado o robado también lo cumple.
    - `basica_en`: dio la cédula del titular. Es lo mínimo para un tercero (un familiar) y, junto con el código, para datos confidenciales.
    - `fuerte_en`: además confirmó el código de un solo uso enviado por WhatsApp al número registrado del cliente.
    """

    __tablename__ = "verificaciones"
    __table_args__ = (
        UniqueConstraint("tenant_id", "contacto_id", "cliente_id", name="uq_verificaciones_contacto_cliente"),
        Index("ix_verificaciones_contacto", "contacto_id", "actualizado"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    contacto_id: Mapped[int] = mapped_column(ForeignKey("contactos.id", ondelete="CASCADE"))
    cliente_id: Mapped[int] = mapped_column(Integer)
    nombre_declarado: Mapped[str | None] = mapped_column(String(120))  # lo que dijo llamarse quien escribe
    relacion: Mapped[str | None] = mapped_column(String(60))  # «titular», «hijo», «vecino»... lo que dijo ser (no verificado)
    coincide_numero: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    numero_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    basica_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fuerte_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    codigo_hash: Mapped[str | None] = mapped_column(String(64))  # nunca el código en claro
    codigo_expira: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    codigo_intentos: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    creado: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    actualizado: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
