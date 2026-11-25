"""Seguimiento automático: si un prospecto dejó la venta a medias, se le escribe una sola vez para retomarla.

Solo si el cliente escribió hace entre 1 y 20 h (dentro de la ventana gratuita de 24 h de WhatsApp; después haría falta una
plantilla aprobada por Meta) y dentro del horario comercial del ISP (08:30 a 19:30, su hora local).
"""

import logging
from datetime import datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from fuyu.canales.whatsapp.cliente import ErrorWhatsApp, FabricaClientes
from fuyu.canales.whatsapp.mensajes import Texto
from fuyu.canales.whatsapp.procesador import registrar_saliente
from fuyu.nucleo.modelos import Contacto, Tenant

log = logging.getLogger(__name__)

ESPERA_MINIMA = timedelta(hours=1)  # antes de eso, probablemente sigue pensándolo
VENTANA = timedelta(hours=20)  # la ventana gratuita de WhatsApp es de 24 h: se deja margen para no cruzarla enviando
INICIO, FIN = time(8, 30), time(19, 30)  # horario comercial en la hora local DEL ISP

MENSAJE = ("Hola, mi estimado/a 😊 Quedé pendiente de ayudarle con su instalación de internet. "
           "¿Desea que continuemos? Si tiene alguna duda sobre los planes, con gusto le ayudo.")


def pendientes(db: Session, ahora: datetime) -> list[tuple[Contacto, Tenant]]:
    return list(db.execute(
        select(Contacto, Tenant).join(Tenant, Tenant.id == Contacto.tenant_id).where(
            Tenant.activo.is_(True), Tenant.agentes.any("ventas"),
            Contacto.agente_activo == "ventas", Contacto.modo == "bot",
            Contacto.ventas_orden_en.is_(None), Contacto.seguimiento_en.is_(None),
            Contacto.ultimo_mensaje_entrante <= ahora - ESPERA_MINIMA,
            Contacto.ultimo_mensaje_entrante >= ahora - VENTANA,
        )).all())


def en_horario_comercial(tenant: Tenant, ahora: datetime) -> bool:
    return INICIO <= ahora.astimezone(tenant.zona).time() <= FIN


def enviar_seguimientos(db: Session, ahora: datetime, fabrica: FabricaClientes) -> int:
    enviados = 0
    for contacto, tenant in pendientes(db, ahora):
        if not en_horario_comercial(tenant, ahora):  # cada ISP con su reloj: 10:00 en Quito no es 10:00 en otra zona
            continue
        saliente, wamid, error = Texto(texto=MENSAJE), None, None
        try:
            wamid = fabrica(tenant).enviar(contacto.telefono, saliente)
        except ErrorWhatsApp as e:
            error = str(e)
            log.error("No se pudo enviar el seguimiento al contacto %s: %s", contacto.id, e)
        registrar_saliente(db, tenant, contacto, saliente, wamid, error)
        contacto.seguimiento_en = ahora  # una sola vez, aun si falló: no insistir
        db.commit()
        enviados += error is None
    return enviados
