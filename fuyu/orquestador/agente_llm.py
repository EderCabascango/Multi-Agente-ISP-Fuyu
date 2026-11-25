"""Bucle de un agente: el modelo decide, el gateway ejecuta, hasta que responde o pasa a un humano."""

import logging
from dataclasses import dataclass
from typing import Any

from fuyu.gateway import ToolGateway
from fuyu.orquestador.llm import ModeloLLM, a_formato_openai

log = logging.getLogger(__name__)

PASAR_A_HUMANO = {
    "type": "function",
    "function": {
        "name": "pasar_a_humano",
        "description": "Transfiere la conversación a una persona del ISP. Úsala si el cliente está molesto, hace un "
                       "reclamo o trata temas legales, pide algo que no puedes dar, o no sabes cómo ayudarlo.",
        "parameters": {
            "type": "object",
            "properties": {"motivo": {"type": "string", "description": "Por qué, en una frase, para la persona que atenderá"}},
            "required": ["motivo"], "additionalProperties": False,
        },
    },
}


@dataclass
class ResultadoAgente:
    texto: str | None = None
    traspaso: str | None = None  # motivo, si hay que pasar a una persona


def ejecutar_agente(
    llm: ModeloLLM, gateway: ToolGateway, *, sistema: str, historial: list[dict[str, Any]], max_pasos: int,
    con_traspaso: bool = True,
) -> ResultadoAgente:
    herramientas = a_formato_openai(gateway.esquemas()) + ([PASAR_A_HUMANO] if con_traspaso else [])
    mensajes: list[dict[str, Any]] = [{"role": "system", "content": sistema}, *historial]

    for _ in range(max_pasos):
        r = llm.completar(tamano="grande", mensajes=mensajes, herramientas=herramientas)
        if not r.herramientas:
            texto = (r.texto or "").strip()
            if not texto:
                return ResultadoAgente(traspaso="El modelo no produjo respuesta")
            return ResultadoAgente(texto=texto)

        mensajes.append(r.como_mensaje())
        for llamada in r.herramientas:
            if llamada.nombre == "pasar_a_humano":
                motivo = str(llamada.argumentos.get("motivo") or "El agente pidió ayuda humana")[:300]
                return ResultadoAgente(texto=(r.texto or "").strip() or None, traspaso=motivo)
            resultado = gateway.ejecutar(llamada.nombre, llamada.argumentos)
            mensajes.append({"role": "tool", "tool_call_id": llamada.id, "content": resultado.a_texto()})

    log.warning("El agente %s agotó %s pasos sin responder", gateway.contexto.agente, max_pasos)
    return ResultadoAgente(traspaso="El agente no logró resolver en el máximo de pasos")
