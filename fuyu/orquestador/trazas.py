"""Trazas en Langfuse: una traza por mensaje, con tenant y conversación para medir costo por ISP.

Sin claves LANGFUSE_* no hace nada (dev y tests). En prod las claves son obligatorias (ver Settings).
"""

import logging
from contextlib import contextmanager, nullcontext
from functools import lru_cache
from typing import Any

from fuyu.nucleo.config import get_settings

log = logging.getLogger(__name__)


@lru_cache
def _cliente():
    s = get_settings()
    if not s.langfuse_configurado:
        return None
    from langfuse import Langfuse

    return Langfuse(public_key=s.langfuse_public_key, secret_key=s.langfuse_secret_key, host=s.langfuse_host,
                    environment=s.entorno)


def activas() -> bool:
    return _cliente() is not None


@contextmanager
def traza(*, tenant_slug: str, contacto_id: int, conversacion: str, entrada: str | None):
    """Abre la traza del mensaje. Entrega una función `salida(dict)` para registrar el resultado."""
    cliente = _cliente()
    if cliente is None:
        yield lambda _salida: None
        return
    from langfuse import propagate_attributes

    with cliente.start_as_current_observation(name="mensaje-whatsapp", as_type="span", input=entrada) as span:
        with propagate_attributes(
            user_id=f"{tenant_slug}:{contacto_id}", session_id=conversacion,
            tags=[f"tenant:{tenant_slug}"], metadata={"tenant": tenant_slug},
        ):
            def salida(datos: dict[str, Any]) -> None:
                span.update(output=datos)

            yield salida


def vaciar() -> None:
    """Envía lo pendiente (al apagar el servidor)."""
    cliente = _cliente()
    if cliente is not None:
        try:
            cliente.flush()
        except Exception:
            log.warning("No se pudieron enviar las trazas pendientes a Langfuse", exc_info=True)
