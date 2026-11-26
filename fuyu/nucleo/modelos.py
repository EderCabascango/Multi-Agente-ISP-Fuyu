"""Tablas de la plataforma: tenants (cada ISP), sus claves de API y sus contactos."""

from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import (ARRAY, BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Integer, String, Text,
                        UniqueConstraint, func, text)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from fuyu.nucleo.config import get_settings
from fuyu.nucleo.db import Base, PorTenant

MODOS = ("bot", "humano")


class Tenant(Base):
    __tablename__ = "tenants"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(40), unique=True)
    nombre: Mapped[str] = mapped_column(String(120))
    activo: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    # Módulos de agentes que el ISP contrató (nombres de fuyu.agentes.IMPLEMENTADOS).
    agentes: Mapped[list[str]] = mapped_column(ARRAY(String(30)), default=list, server_default=text("'{}'"))
    ics_token: Mapped[str] = mapped_column(String(64), unique=True)
    # Número de WhatsApp del ISP: identifica a qué tenant pertenece cada mensaje que llega al webhook.
    whatsapp_phone_number_id: Mapped[str | None] = mapped_column(String(32), unique=True)
    whatsapp_token_cifrado: Mapped[str | None] = mapped_column(Text)
    # API REST del ERP de este ISP (la clave se guarda cifrada).
    erp_url: Mapped[str | None] = mapped_column(String(300))
    erp_clave_cifrada: Mapped[str | None] = mapped_column(Text)
    # Secreto compartido con el ERP para firmar los eventos que nos envía (HMAC-SHA256), cifrado.
    erp_webhook_secreto_cifrado: Mapped[str | None] = mapped_column(Text)
    # Dónde está el ISP: define "hoy" y el horario comercial de sus clientes (comprobantes, seguimientos).
    zona_horaria: Mapped[str] = mapped_column(String(64), default="America/Guayaquil", server_default="America/Guayaquil")
    pais: Mapped[str] = mapped_column(String(2), default="EC", server_default="EC")  # ISO 3166-1 alfa-2
    # Plantillas aprobadas por Meta (HSM) para avisar de un pago cuando ya pasó la ventana de 24 h. {{1}} = monto o motivo.
    plantilla_pago_aprobado: Mapped[str | None] = mapped_column(String(100))
    plantilla_pago_rechazado: Mapped[str | None] = mapped_column(String(100))
    plantilla_idioma: Mapped[str] = mapped_column(String(10), default="es", server_default="es")
    # Plantilla de autenticación de Meta para el código de un solo uso cuando el titular no ha escrito en 24 h. {{1}} = código.
    plantilla_codigo_verificacion: Mapped[str | None] = mapped_column(String(100))
    # Cuántos tokens del LLM puede gastar el ISP por mes (None = sin límite). Al agotarse, las conversaciones pasan a una persona.
    limite_tokens_mes: Mapped[int | None] = mapped_column(BigInteger)
    politica_privacidad_url: Mapped[str | None] = mapped_column(String(300))  # se cita en el aviso del primer mensaje
    traspaso_webhook_url: Mapped[str | None] = mapped_column(String(300))  # a dónde avisar cuando una conversación pasa a una persona
    # Cuentas bancarias donde el ISP recibe pagos: [{"banco": ..., "cuenta": ..., "titular": ...}]. Las usa el
    # agente de pagos para comprobar que el comprobante fue a una cuenta del ISP.
    cuentas_pago: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    creado: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    actualizado: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    @property
    def zona(self) -> ZoneInfo:
        """Zona horaria del ISP. Si alguien guardó una inválida (no pasa por la API) cae a la del negocio, no revienta."""
        try:
            return ZoneInfo(self.zona_horaria)
        except (ZoneInfoNotFoundError, ValueError):
            return ZoneInfo(get_settings().tz_negocio)

    @property
    def erp_configurado(self) -> bool:
        return bool(self.erp_url and self.erp_clave_cifrada)

    @property
    def erp_webhook_configurado(self) -> bool:
        return bool(self.erp_webhook_secreto_cifrado)

    @property
    def whatsapp_configurado(self) -> bool:
        return bool(self.whatsapp_phone_number_id and self.whatsapp_token_cifrado)


class ClaveApi(Base):
    """Solo se guarda el hash SHA-256: la clave en claro se muestra una única vez al crearla."""

    __tablename__ = "claves_api"

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    nombre: Mapped[str] = mapped_column(String(80))
    prefijo: Mapped[str] = mapped_column(String(12))
    hash: Mapped[str] = mapped_column(String(64), unique=True)
    creada: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    revocada: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Contacto(PorTenant, Base):
    """Una persona que escribe por WhatsApp a un ISP; los agentes cuelgan sus datos de ella."""

    __tablename__ = "contactos"
    __table_args__ = (
        UniqueConstraint("tenant_id", "telefono", name="uq_contactos_tenant_telefono"),
        CheckConstraint("modo IN ('bot', 'humano')", name="ck_contactos_modo"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    telefono: Mapped[str] = mapped_column(String(20))
    nombre: Mapped[str | None] = mapped_column(String(120))
    modo: Mapped[str] = mapped_column(String(10), default="bot", server_default="bot")
    # Traspaso a una persona: mientras modo='humano' los agentes no responden en este chat.
    traspaso_motivo: Mapped[str | None] = mapped_column(String(300))
    traspaso_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Último agente que atendió: ayuda a seguir la conversación ("ok, gracias" no cambia de tema).
    agente_activo: Mapped[str | None] = mapped_column(String(30))
    # Ventas: cuándo se creó su orden de instalación (ya no necesita seguimiento) y cuándo se le escribió para retomar.
    ventas_orden_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    seguimiento_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Cuándo se le mostró el aviso de privacidad (primer mensaje).
    aviso_privacidad_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Intentos fallidos de verificar una cédula; al llegar al tope el número queda bloqueado un rato (anti-enumeración).
    verif_fallos: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    verif_bloqueado_hasta: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Para la ventana de 24 h de WhatsApp.
    ultimo_mensaje_entrante: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    creado: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    actualizado: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
