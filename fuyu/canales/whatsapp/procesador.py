"""Circuito de un mensaje entrante: dedupe → lead → agente → envío → historial.

Lo usan el webhook (en background) y /simular (en línea), así ambos se comportan igual.
"""

import logging
import threading
from collections import defaultdict

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from fuyu.nucleo.config import get_settings
from fuyu.nucleo.db import get_sessionmaker
from fuyu.agentes.ventas.leads import obtener_o_crear_lead
from fuyu.agentes.ventas.modelos import Lead
from fuyu.canales.whatsapp.modelos import Mensaje
from fuyu.nucleo.telefonos import TelefonoInvalido
from fuyu.agentes.base import Agente
from fuyu.canales.whatsapp.cliente import ClienteWhatsApp, ErrorWhatsApp
from fuyu.canales.whatsapp.mensajes import MensajeEntrante, Saliente, extraer_mensajes

log = logging.getLogger(__name__)

# Un candado por teléfono: si el cliente manda 3 mensajes seguidos, se procesan en orden
# y no en paralelo (importante para el estado de la conversación en la Fase 3).
_candados: dict[str, threading.Lock] = defaultdict(threading.Lock)
_candado_global = threading.Lock()


def _candado(telefono: str) -> threading.Lock:
    with _candado_global:
        return _candados[telefono]


def _registrar_entrante(db: Session, lead: Lead, m: MensajeEntrante) -> bool:
    """Guarda el mensaje. Devuelve False si ese message_id ya se había recibido (reenvío de Meta)."""
    res = db.execute(
        insert(Mensaje)
        .values(lead_id=lead.id, direccion="entrante", wa_message_id=m.message_id, tipo=m.tipo,
                texto=m.texto, datos=m.crudo or None)
        .on_conflict_do_nothing(index_elements=["wa_message_id"])
        .returning(Mensaje.id)
    )
    return res.scalar() is not None


def _registrar_saliente(db: Session, lead: Lead, s: Saliente, wa_message_id: str | None, error: str | None) -> None:
    datos = s.model_dump()
    if error:
        datos["error"] = error
    db.add(Mensaje(lead_id=lead.id, direccion="saliente", wa_message_id=wa_message_id, tipo=s.tipo,
                   texto=s.legible(), datos=datos))


def procesar_mensaje(
    db: Session, entrante: MensajeEntrante, agente: Agente, cliente: ClienteWhatsApp
) -> list[Saliente] | None:
    """Devuelve lo que respondió el agente, o None si el mensaje era un duplicado."""
    with _candado(entrante.telefono):
        lead = obtener_o_crear_lead(db, entrante.telefono)
        if not _registrar_entrante(db, lead, entrante):
            db.rollback()
            log.info("Mensaje duplicado ignorado: %s", entrante.message_id)
            return None
        if lead.ultimo_mensaje_entrante is None or entrante.recibido > lead.ultimo_mensaje_entrante:
            lead.ultimo_mensaje_entrante = entrante.recibido
        db.commit()

        try:
            cliente.marcar_leido(entrante.message_id)
        except ErrorWhatsApp as e:
            log.warning("No se pudo marcar como leído: %s", e)

        respuestas = agente.responder(db, lead, entrante)
        for r in respuestas:
            wamid, error = None, None
            try:
                wamid = cliente.enviar(lead.telefono, r)
            except ErrorWhatsApp as e:
                error = str(e)
                log.error("Fallo al enviar a %s: %s", lead.telefono, e)
            _registrar_saliente(db, lead, r, wamid, error)
        db.commit()
        return respuestas


def procesar_payload(payload: dict, agente: Agente, cliente: ClienteWhatsApp) -> None:
    """Tarea en background del webhook. Nunca lanza: un error en un mensaje no frena los demás."""
    s = get_settings()
    db = get_sessionmaker()()
    try:
        for m in extraer_mensajes(payload, s.whatsapp_phone_number_id or None):
            try:
                procesar_mensaje(db, m, agente, cliente)
            except TelefonoInvalido:
                log.warning("Teléfono inválido en el webhook: %r", m.telefono)
            except Exception:
                db.rollback()
                log.exception("Error procesando el mensaje %s", m.message_id)
    finally:
        db.close()
