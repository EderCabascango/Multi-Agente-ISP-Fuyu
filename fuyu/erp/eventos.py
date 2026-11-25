"""POST /erp/eventos: el ERP avisa (pago aprobado o rechazado, servicio reactivado...) y la plataforma avisa al cliente.

El ISP se identifica con su clave de API; la firma HMAC-SHA256 del cuerpo crudo (secreto compartido, por ISP) prueba
que el aviso viene de su ERP. Un reenvío con el mismo id se confirma sin volver a avisar al cliente.
"""

import hashlib
import hmac
import logging
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from fuyu.canales.whatsapp.cliente import ErrorWhatsApp, FabricaClientes, get_fabrica_clientes
from fuyu.canales.whatsapp.mensajes import Texto
from fuyu.canales.whatsapp.procesador import registrar_saliente
from fuyu.erp.cliente import ErpError, FabricaErp, get_fabrica_erp
from fuyu.erp.contrato import EventoERP
from fuyu.erp.modelos import EventoRecibido
from fuyu.nucleo.contactos import buscar_contacto
from fuyu.nucleo.db import get_db
from fuyu.nucleo.modelos import Tenant
from fuyu.nucleo.secretos import descifrar
from fuyu.nucleo.seguridad import tenant_actual
from fuyu.nucleo.telefonos import TelefonoInvalido
from fuyu.nucleo.tiempo import obtener_ahora

log = logging.getLogger(__name__)
router = APIRouter(prefix="/erp", tags=["erp"])

# WhatsApp solo permite mensajes libres dentro de las 24 h siguientes al último mensaje del cliente.
VENTANA = timedelta(hours=24)


def firma_valida(cuerpo: bytes, cabecera: str | None, secreto: str) -> bool:
    if not secreto or not cabecera or not cabecera.startswith("sha256="):
        return False
    esperado = hmac.new(secreto.encode(), cuerpo, hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperado, cabecera.removeprefix("sha256="))


def _monto(datos: dict) -> str:
    try:
        return f" de ${float(datos['monto']):.2f}"
    except (KeyError, TypeError, ValueError):
        return ""


def mensaje_para(e: EventoERP) -> str | None:
    """Texto para el cliente; None si el evento no se le avisa (p. ej. un incidente general)."""
    if e.cliente_id is None:
        return None
    if e.tipo == "pago.aprobado":
        return f"¡Su pago{_monto(e.datos)} fue validado, mi estimado/a! Muchas gracias. 🙏"
    if e.tipo == "pago.rechazado":
        motivo = str(e.datos.get("motivo") or "").strip()[:200]
        detalle = f" Motivo: {motivo}." if motivo else ""
        return f"No pudimos validar su pago.{detalle} Si desea, escríbame por aquí y le ayudo a revisarlo. 🙏"
    if e.tipo == "servicio.reactivado":
        return "Su servicio de internet ya está activo nuevamente. ✅ Gracias por su pago."
    if e.tipo == "ticket.cerrado":
        n = e.datos.get("ticket_id")
        return f"Su ticket{f' #{n}' if n else ''} fue resuelto. Si el problema continúa, escríbame por aquí. 🙏"
    return None


def plantilla_para(tenant: Tenant, e: EventoERP) -> tuple[str, list[str]] | None:
    """(plantilla, parámetros) para avisar de un pago fuera de la ventana de 24 h, si el ISP la tiene configurada.

    Convención de la plantilla en Meta: pago aprobado -> {{1}} = monto («$70.00», o «su pago» si el ERP no lo envió);
    pago rechazado -> {{1}} = motivo (o «sin detalle»)."""
    if e.tipo == "pago.aprobado" and tenant.plantilla_pago_aprobado:
        return tenant.plantilla_pago_aprobado, [_monto(e.datos).removeprefix(" de ") or "su pago"]
    if e.tipo == "pago.rechazado" and tenant.plantilla_pago_rechazado:
        return tenant.plantilla_pago_rechazado, [str(e.datos.get("motivo") or "").strip()[:200] or "sin detalle"]
    return None


def avisar(db: Session, tenant: Tenant, e: EventoERP, erp, whatsapp, ahora: datetime) -> str:
    texto = mensaje_para(e)
    if texto is None:
        return "sin_aviso"
    try:
        cliente = erp.cliente(e.cliente_id)
    except ErpError:
        log.exception("No se pudo obtener al cliente %s para avisarle del evento %s", e.cliente_id, e.id)
        return "error"
    # El cliente puede tener varios teléfonos: se avisa al que ya conversó con el bot.
    contacto = None
    for tel in cliente.telefonos:
        try:
            contacto = buscar_contacto(db, tenant.id, tel)
        except TelefonoInvalido:
            continue
        if contacto:
            break
    if contacto is None:
        return "sin_contacto"
    fuera_de_ventana = contacto.ultimo_mensaje_entrante is None or ahora - contacto.ultimo_mensaje_entrante > VENTANA
    plantilla = plantilla_para(tenant, e) if fuera_de_ventana else None
    if fuera_de_ventana and plantilla is None:
        return "sin_ventana"  # sin plantilla HSM configurada no se puede escribir: queda registrado, no se pierde en silencio
    wamid = error = None
    if plantilla:
        nombre, parametros = plantilla
        saliente = Texto(texto=f"[Plantilla {nombre}] " + " · ".join(parametros))  # lo que queda en el historial
    else:
        saliente = Texto(texto=texto)
    try:
        wamid = (whatsapp.enviar_plantilla(contacto.telefono, nombre, tenant.plantilla_idioma, parametros) if plantilla
                 else whatsapp.enviar(contacto.telefono, saliente))
    except ErrorWhatsApp as ex:
        error = str(ex)
        log.error("No se pudo avisar al contacto %s del evento %s: %s", contacto.id, e.id, ex)
    registrar_saliente(db, tenant, contacto, saliente, wamid, error)
    if error:
        return "error"
    return "notificado_plantilla" if plantilla else "notificado"


@router.post("/eventos")
async def recibir_evento(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(tenant_actual),
    fabrica_erp: FabricaErp = Depends(get_fabrica_erp),
    fabrica_wa: FabricaClientes = Depends(get_fabrica_clientes),
    ahora: datetime = Depends(obtener_ahora),
):
    cuerpo = await request.body()
    secreto = descifrar(tenant.erp_webhook_secreto_cifrado) if tenant.erp_webhook_configurado else ""
    if not firma_valida(cuerpo, request.headers.get("X-ERP-Signature"), secreto):
        log.warning("Evento del ERP con firma inválida (tenant %s)", tenant.slug)
        raise HTTPException(401, "Firma inválida")
    try:
        evento = EventoERP.model_validate_json(cuerpo)
    except ValueError as ex:
        raise HTTPException(422, f"Evento inválido: {ex}") from ex

    nuevo = db.execute(
        insert(EventoRecibido)
        .values(tenant_id=tenant.id, evento_id=evento.id, tipo=evento.tipo, cliente_id=evento.cliente_id)
        .on_conflict_do_nothing(constraint="uq_eventos_erp_tenant_evento")
        .returning(EventoRecibido.id)
    ).scalar()
    if nuevo is None:
        db.rollback()
        return {"status": "ok", "duplicado": True}

    try:
        resultado = avisar(db, tenant, evento, fabrica_erp(tenant), fabrica_wa(tenant), ahora)
    except Exception:
        # El evento ya quedó recibido: se responde 200 para que el ERP no reintente; el fallo queda en el registro.
        log.exception("Falló el aviso del evento %s", evento.id)
        db.rollback()
        db.execute(insert(EventoRecibido).values(tenant_id=tenant.id, evento_id=evento.id, tipo=evento.tipo)
                   .on_conflict_do_nothing(constraint="uq_eventos_erp_tenant_evento"))
        resultado = "error"
    fila = db.scalar(select(EventoRecibido).where(EventoRecibido.tenant_id == tenant.id,
                                                  EventoRecibido.evento_id == evento.id))
    fila.resultado = resultado
    db.commit()
    return {"status": "ok", "resultado": resultado}
