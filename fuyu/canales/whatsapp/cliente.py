"""Clientes para enviar mensajes: Meta (real), simulado (tests y /simular) y consola (dev sin credenciales)."""

import logging
import time
import uuid
from collections.abc import Callable
from functools import lru_cache
from typing import Protocol

import httpx

from fuyu.canales.whatsapp.mensajes import Saliente
from fuyu.nucleo.config import get_settings
from fuyu.nucleo.modelos import Tenant
from fuyu.nucleo.secretos import descifrar

log = logging.getLogger(__name__)

_REINTENTABLES = {429, 500, 502, 503, 504}


class ErrorWhatsApp(Exception):
    def __init__(self, status: int, detalle: str):
        super().__init__(f"WhatsApp respondió {status}: {detalle}")
        self.status = status
        self.detalle = detalle


class ClienteWhatsApp(Protocol):
    def enviar(self, telefono: str, mensaje: Saliente) -> str | None:
        """Envía el mensaje y devuelve el id que asigna WhatsApp (wamid)."""
        ...

    def marcar_leido(self, message_id: str) -> None: ...

    def descargar_media(self, media_id: str) -> tuple[bytes, str]:
        """Descarga una imagen o documento que envió el cliente. Devuelve (contenido, tipo MIME)."""
        ...

    def enviar_plantilla(self, telefono: str, nombre_plantilla: str, idioma: str, parametros: list[str]) -> str | None:
        """Envía una plantilla aprobada por Meta (HSM): la única forma de escribir pasadas 24 h del último mensaje del cliente.
        `parametros` llena {{1}}, {{2}}... del cuerpo en orden. Devuelve el id del mensaje."""
        ...


MAX_MEDIA_BYTES = 8 * 1024 * 1024


class ClienteMeta:
    def __init__(
        self,
        token: str,
        phone_number_id: str,
        version: str = "v23.0",
        http: httpx.Client | None = None,
        reintentos: int = 2,
        espera_base: float = 0.5,
    ):
        self._token = token
        self.url = f"https://graph.facebook.com/{version}/{phone_number_id}/messages"
        self._http = http or httpx.Client(timeout=15)
        self.reintentos = reintentos
        self.espera_base = espera_base

    def _post(self, payload: dict) -> dict:
        headers = {"Authorization": f"Bearer {self._token}"}
        for intento in range(self.reintentos + 1):
            ultimo = intento == self.reintentos
            try:
                r = self._http.post(self.url, json=payload, headers=headers)
            except httpx.TransportError as e:
                if ultimo:
                    raise ErrorWhatsApp(0, f"error de red: {e}") from e
            else:
                if r.status_code not in _REINTENTABLES or ultimo:
                    if r.is_error:
                        raise ErrorWhatsApp(r.status_code, r.text[:500])
                    return r.json()
            time.sleep(self.espera_base * 2**intento)
        raise AssertionError("inalcanzable")

    def enviar(self, telefono: str, mensaje: Saliente) -> str | None:
        datos = self._post(mensaje.a_payload(telefono))
        mensajes = datos.get("messages") or [{}]
        return mensajes[0].get("id")

    def marcar_leido(self, message_id: str) -> None:
        self._post({"messaging_product": "whatsapp", "status": "read", "message_id": message_id})

    def enviar_plantilla(self, telefono: str, nombre_plantilla: str, idioma: str, parametros: list[str]) -> str | None:
        plantilla: dict = {"name": nombre_plantilla, "language": {"code": idioma}}
        if parametros:
            plantilla["components"] = [{"type": "body", "parameters": [{"type": "text", "text": p[:1024]} for p in parametros]}]
        datos = self._post({"messaging_product": "whatsapp", "recipient_type": "individual", "to": telefono,
                            "type": "template", "template": plantilla})
        return (datos.get("messages") or [{}])[0].get("id")

    def descargar_media(self, media_id: str) -> tuple[bytes, str]:
        """Meta entrega primero la URL temporal del archivo y luego el archivo (ambos con el token)."""
        headers = {"Authorization": f"Bearer {self._token}"}
        base = self.url.removesuffix("/messages").rsplit("/", 1)[0]
        try:
            meta = self._http.get(f"{base}/{media_id}", headers=headers)
            if meta.is_error:
                raise ErrorWhatsApp(meta.status_code, meta.text[:300])
            info = meta.json()
            if int(info.get("file_size") or 0) > MAX_MEDIA_BYTES:
                raise ErrorWhatsApp(413, "El archivo es demasiado grande")
            r = self._http.get(info["url"], headers=headers)
        except httpx.TransportError as e:
            raise ErrorWhatsApp(0, f"error de red: {e}") from e
        if r.is_error:
            raise ErrorWhatsApp(r.status_code, r.text[:300])
        if len(r.content) > MAX_MEDIA_BYTES:
            raise ErrorWhatsApp(413, "El archivo es demasiado grande")
        return r.content, info.get("mime_type") or r.headers.get("content-type", "application/octet-stream")


class ClienteSimulado:
    """Guarda lo que se habría enviado, sin llamar a Meta."""

    def __init__(self):
        self.enviados: list[tuple[str, Saliente]] = []
        self.leidos: list[str] = []
        self.plantillas: list[tuple[str, str, str, list[str]]] = []  # (teléfono, plantilla, idioma, parámetros)
        self.medios: dict[str, tuple[bytes, str]] = {}  # media_id -> (contenido, mime): lo que "descargaría" de Meta

    def enviar(self, telefono: str, mensaje: Saliente) -> str | None:
        self.enviados.append((telefono, mensaje))
        return f"sim-{uuid.uuid4().hex}"

    def marcar_leido(self, message_id: str) -> None:
        self.leidos.append(message_id)

    def enviar_plantilla(self, telefono: str, nombre_plantilla: str, idioma: str, parametros: list[str]) -> str | None:
        self.plantillas.append((telefono, nombre_plantilla, idioma, list(parametros)))
        return f"sim-tpl-{uuid.uuid4().hex}"

    def descargar_media(self, media_id: str) -> tuple[bytes, str]:
        if media_id not in self.medios:
            raise ErrorWhatsApp(404, f"Media {media_id} no disponible en el simulador")
        return self.medios[media_id]

    def textos(self) -> list[str]:
        return [m.legible() for _, m in self.enviados]


class ClienteConsola(ClienteSimulado):
    """Para dev sin credenciales de Meta: escribe en el log lo que se enviaría."""

    def enviar(self, telefono: str, mensaje: Saliente) -> str | None:
        log.info("[WhatsApp simulado → %s]\n%s", telefono, mensaje.legible())
        return super().enviar(telefono, mensaje)


FabricaClientes = Callable[[Tenant], ClienteWhatsApp]


@lru_cache(maxsize=256)
def _cliente_meta(phone_number_id: str, token: str, version: str) -> ClienteMeta:
    return ClienteMeta(token, phone_number_id, version)


_consola = ClienteConsola()


def cliente_de_tenant(tenant: Tenant) -> ClienteWhatsApp:
    """Cliente con el número y el token del ISP. Sin credenciales, solo escribe en el log."""
    if tenant.whatsapp_configurado:
        token = descifrar(tenant.whatsapp_token_cifrado)
        return _cliente_meta(tenant.whatsapp_phone_number_id, token, get_settings().whatsapp_api_version)
    log.warning("Tenant %s sin WhatsApp configurado: los mensajes salientes solo se escriben en el log", tenant.slug)
    return _consola


def get_fabrica_clientes() -> FabricaClientes:
    """Dependencia de FastAPI; los tests la reemplazan por un cliente simulado."""
    return cliente_de_tenant
