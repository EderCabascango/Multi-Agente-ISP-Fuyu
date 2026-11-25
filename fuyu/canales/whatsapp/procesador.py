"""Circuito de un mensaje entrante: tenant → dedupe → contacto → agente → envío → historial.

Lo usan el webhook (en background) y /simular (en línea), así ambos se comportan igual.
"""

import logging
import threading
from collections import defaultdict

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from fuyu.agentes.base import Agente
from fuyu.canales.whatsapp.cliente import ClienteWhatsApp, ErrorWhatsApp, FabricaClientes
from fuyu.canales.whatsapp.mensajes import MensajeEntrante, Saliente, extraer_mensajes
from fuyu.canales.whatsapp.modelos import Mensaje
from fuyu.nucleo.contactos import obtener_o_crear_contacto
from fuyu.nucleo.db import get_sessionmaker
from fuyu.nucleo.modelos import Contacto, Tenant
from fuyu.nucleo.telefonos import TelefonoInvalido

log = logging.getLogger(__name__)

# Un candado por (tenant, teléfono): si el cliente manda 3 mensajes seguidos, se procesan en orden
# y no en paralelo (importante para el estado de la conversación).
_candados: dict[tuple[int, str], threading.Lock] = defaultdict(threading.Lock)
_candado_global = threading.Lock()


def _candado(tenant_id: int, telefono: str) -> threading.Lock:
    with _candado_global:
        return _candados[(tenant_id, telefono)]


def _registrar_entrante(
    db: Session, tenant: Tenant, contacto: Contacto, m: MensajeEntrante, reintento: bool = False
) -> bool:
    """Guarda el mensaje. Devuelve False si ese message_id ya se había recibido (reenvío de Meta).

    En un reintento de la cola, un mensaje guardado pero nunca respondido (el proceso murió a la mitad) se retoma."""
    res = db.execute(
        insert(Mensaje)
        .values(tenant_id=tenant.id, contacto_id=contacto.id, direccion="entrante", wa_message_id=m.message_id,
                tipo=m.tipo, texto=m.texto, datos=m.crudo or None, procesado=False)
        .on_conflict_do_nothing(index_elements=["wa_message_id"])
        .returning(Mensaje.id)
    )
    if res.scalar() is not None:
        return True
    if not reintento:
        return False
    return db.scalar(select(Mensaje.procesado).where(Mensaje.tenant_id == tenant.id,
                                                      Mensaje.wa_message_id == m.message_id)) is False


def registrar_saliente(
    db: Session, tenant: Tenant, contacto: Contacto, s: Saliente, wa_message_id: str | None, error: str | None
) -> None:
    datos = s.model_dump()
    if error:
        datos["error"] = error
    db.add(Mensaje(tenant_id=tenant.id, contacto_id=contacto.id, direccion="saliente", wa_message_id=wa_message_id,
                   tipo=s.tipo, texto=s.legible(), datos=datos))


def procesar_mensaje(
    db: Session, tenant: Tenant, entrante: MensajeEntrante, agente: Agente, cliente: ClienteWhatsApp,
    reintento: bool = False,
) -> list[Saliente] | None:
    """Devuelve lo que respondió el agente, o None si el mensaje era un duplicado."""
    with _candado(tenant.id, entrante.telefono):
        contacto = obtener_o_crear_contacto(db, tenant.id, entrante.telefono)
        if not _registrar_entrante(db, tenant, contacto, entrante, reintento):
            db.rollback()
            log.info("Mensaje duplicado ignorado: %s", entrante.message_id)
            return None
        if contacto.ultimo_mensaje_entrante is None or entrante.recibido > contacto.ultimo_mensaje_entrante:
            contacto.ultimo_mensaje_entrante = entrante.recibido
        db.commit()

        try:
            cliente.marcar_leido(entrante.message_id)
        except ErrorWhatsApp as e:
            log.warning("No se pudo marcar como leído: %s", e)

        respuestas = agente.responder(db, tenant, contacto, entrante)
        for r in respuestas:
            wamid, error = None, None
            try:
                wamid = cliente.enviar(contacto.telefono, r)
            except ErrorWhatsApp as e:
                error = str(e)
                log.error("Fallo al enviar a %s: %s", contacto.telefono, e)
            registrar_saliente(db, tenant, contacto, r, wamid, error)
        db.execute(update(Mensaje).where(Mensaje.tenant_id == tenant.id, Mensaje.wa_message_id == entrante.message_id)
                   .values(procesado=True))
        db.commit()
        return respuestas


def tenant_de_numero(db: Session, phone_number_id: str | None) -> Tenant | None:
    if not phone_number_id:
        return None
    return db.scalar(select(Tenant).where(Tenant.whatsapp_phone_number_id == phone_number_id, Tenant.activo.is_(True)))


def procesar_uno(db: Session, m: MensajeEntrante, agente: Agente, fabrica: FabricaClientes, reintento: bool = False) -> None:
    """Un mensaje del webhook, atribuido al ISP dueño del número que lo recibió. Los errores suben a quien llama."""
    tenant = tenant_de_numero(db, m.phone_number_id)
    if tenant is None:
        log.warning("Mensaje %s para un número sin tenant activo: %r", m.message_id, m.phone_number_id)
        return
    procesar_mensaje(db, tenant, m, agente, fabrica(tenant), reintento)


def procesar_payload(payload: dict, agente: Agente, fabrica: FabricaClientes) -> None:
    """Procesamiento en el mismo proceso (desarrollo, sin Redis). Nunca lanza: un error en un mensaje no frena los demás."""
    db = get_sessionmaker()()
    try:
        for m in extraer_mensajes(payload):
            try:
                procesar_uno(db, m, agente, fabrica)
            except TelefonoInvalido:
                log.warning("Teléfono inválido en el webhook: %r", m.telefono)
            except Exception:
                db.rollback()
                log.exception("Error procesando el mensaje %s", m.message_id)
    finally:
        db.close()
