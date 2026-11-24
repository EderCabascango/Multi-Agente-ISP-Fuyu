"""Webhook de la WhatsApp Cloud API."""

import hashlib
import hmac
import json
import logging

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from fuyu.nucleo.config import get_settings
from fuyu.agentes.base import Agente, get_agente
from fuyu.canales.whatsapp.cliente import FabricaClientes, get_fabrica_clientes
from fuyu.canales.whatsapp.procesador import procesar_payload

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
    background.add_task(procesar_payload, payload, agente, fabrica)
    return {"status": "ok"}
