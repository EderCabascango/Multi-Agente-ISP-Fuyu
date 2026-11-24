"""Memoria de la conversación: los últimos mensajes guardados del contacto, en formato de chat."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from fuyu.canales.whatsapp.modelos import Mensaje

_MAX_CARACTERES = 1000


def historial(db: Session, tenant_id: int, contacto_id: int, *, excepto_wamid: str, limite: int) -> list[dict[str, Any]]:
    """Mensajes previos (sin el actual) del más antiguo al más reciente."""
    filas = db.scalars(
        select(Mensaje)
        .where(Mensaje.tenant_id == tenant_id, Mensaje.contacto_id == contacto_id, Mensaje.texto.is_not(None),
               (Mensaje.wa_message_id.is_(None)) | (Mensaje.wa_message_id != excepto_wamid))
        .order_by(Mensaje.id.desc())
        .limit(limite)
    ).all()
    return [
        {"role": "user" if m.direccion == "entrante" else "assistant", "content": (m.texto or "")[:_MAX_CARACTERES]}
        for m in reversed(filas)
    ]
