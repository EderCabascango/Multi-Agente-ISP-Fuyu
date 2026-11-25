"""Un mensaje entrante de WhatsApp como carga de la cola (y de vuelta)."""

from typing import Any

from fuyu.canales.whatsapp.mensajes import MensajeEntrante


def carga_de(m: MensajeEntrante) -> dict[str, Any]:
    # `crudo` está excluido de model_dump (es grande y no se expone), pero la cola debe conservarlo.
    return {"mensaje": {**m.model_dump(mode="json"), "crudo": m.crudo}}


def mensaje_de(carga: dict[str, Any]) -> MensajeEntrante:
    return MensajeEntrante.model_validate(carga["mensaje"])


def clave_cliente(m: MensajeEntrante | dict[str, Any]) -> str:
    """Los mensajes de un mismo cliente de un mismo ISP comparten partición y se procesan en orden."""
    d = m.model_dump() if isinstance(m, MensajeEntrante) else m.get("mensaje", m)
    return f"{d.get('phone_number_id')}:{d.get('telefono')}"
