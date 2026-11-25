"""Aviso al personal del ISP cuando una conversación pasa a una persona."""

import hashlib
import hmac
import json
import logging

import httpx

from fuyu.nucleo.modelos import Contacto, Tenant
from fuyu.nucleo.secretos import descifrar

log = logging.getLogger(__name__)


def notificar_traspaso(tenant: Tenant, contacto: Contacto, motivo: str, http: httpx.Client | None = None) -> bool:
    """POST al `traspaso_webhook_url` del ISP (su ERP o su panel), firmado con el secreto compartido si existe.

    Mejor esfuerzo: la bandeja `GET /conversaciones/humano` es la fuente de verdad; un fallo aquí solo se registra."""
    if not tenant.traspaso_webhook_url:
        return False
    cuerpo = json.dumps({"evento": "conversacion.traspaso", "contacto_id": contacto.id, "telefono": contacto.telefono,
                         "nombre": contacto.nombre, "motivo": motivo, "agente": contacto.agente_activo}, ensure_ascii=False).encode()
    headers = {"Content-Type": "application/json"}
    if tenant.erp_webhook_configurado:
        firma = hmac.new(descifrar(tenant.erp_webhook_secreto_cifrado).encode(), cuerpo, hashlib.sha256).hexdigest()
        headers["X-Fuyu-Signature"] = f"sha256={firma}"
    try:
        r = (http or httpx).post(tenant.traspaso_webhook_url, content=cuerpo, headers=headers, timeout=3)
        return r.is_success
    except httpx.HTTPError as e:
        log.warning("No se pudo avisar del traspaso al ISP %s: %s", tenant.slug, e)
        return False
