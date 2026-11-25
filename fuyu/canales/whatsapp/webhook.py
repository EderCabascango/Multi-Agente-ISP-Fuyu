"""Webhook de la WhatsApp Cloud API."""

import hashlib
import hmac
import json
import logging

import redis

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from fuyu.nucleo.config import get_settings
from fuyu.agentes.base import Agente, get_agente
from fuyu.canales.whatsapp.cliente import FabricaClientes, get_fabrica_clientes
from fuyu.canales.whatsapp.mensajes import extraer_mensajes
from fuyu.canales.whatsapp.procesador import procesar_payload
from fuyu.cola import ColaRedis, get_cola
from fuyu.cola.mensajes import carga_de, clave_cliente

log = logging.getLogger(__name__)
router = APIRouter(tags=["whatsapp"])


def firma_valida(cuerpo: bytes, cabecera: str | None, app_secret: str) -> bool:
    """X-Hub-Signature-256: 'sha256=' + HMAC-SHA256(app_secret, cuerpo crudo)."""
    if not app_secret or not cabecera or not cabecera.startswith("sha256="):
        return False
    esperado = hmac.new(app_secret.encode(), cuerpo, hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperado, cabecera.removeprefix("sha256="))


@router.get("/webhook", response_class=PlainTextResponse)
def verificar(
    modo: str = Query("", alias="hub.mode"),
    token: str = Query("", alias="hub.verify_token"),
    challenge: str = Query("", alias="hub.challenge"),
):
    esperado = get_settings().whatsapp_verify_token
    if modo == "subscribe" and esperado and hmac.compare_digest(token.encode(), esperado.encode()):
        return challenge
    raise HTTPException(403, "Token de verificación inválido")


@router.post("/webhook")
async def recibir(
    request: Request,
    background: BackgroundTasks,
    agente: Agente = Depends(get_agente),
    fabrica: FabricaClientes = Depends(get_fabrica_clientes),
    cola: ColaRedis | None = Depends(get_cola),
):
    cuerpo = await request.body()
    if not firma_valida(cuerpo, request.headers.get("X-Hub-Signature-256"), get_settings().whatsapp_app_secret):
        log.warning("Webhook con firma inválida")
        raise HTTPException(401, "Firma inválida")
    try:
        payload = json.loads(cuerpo)
    except ValueError as e:
        raise HTTPException(400, "JSON inválido") from e
    # Respondemos 200 de inmediato; el agente trabaja después (Meta reintenta si tardamos).
    if cola is None:  # desarrollo: en el mismo proceso, sin reintentos
        background.add_task(procesar_payload, payload, agente, fabrica)
        return {"status": "ok"}
    try:
        for m in extraer_mensajes(payload):
            cola.encolar(clave_cliente(m), carga_de(m))
    except redis.RedisError as e:
        # 503: Meta reintenta el webhook; lo ya encolado se deduplica por message_id.
        log.error("No se pudo encolar el mensaje: %s", e)
        raise HTTPException(503, "Cola no disponible") from e
    return {"status": "ok"}
