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
        "description": "Avisa a una persona del ISP. Úsala si el cliente la pide, está molesto, hace un reclamo o trata temas "
                       "legales, o hay algo que solo una persona puede resolver. Si él no la pidió, tú sigues atendiendo.",
        "parameters": {
            "type": "object",
            "properties": {
                "motivo": {"type": "string", "description": "Por qué, en una frase, para la persona que atenderá"},
                "el_cliente_lo_pidio": {"type": "boolean", "description": "true solo si el cliente pidió o aceptó hablar con una "
                                        "persona, está molesto o es un tema legal"},
            },
            "required": ["motivo"], "additionalProperties": False,
        },
    },
}


@dataclass
class ResultadoAgente:
    texto: str | None = None
    traspaso: str | None = None  # motivo, si hay que avisar a una persona
    lo_pidio: bool = False  # el cliente la pidió: el bot se calla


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
                return ResultadoAgente(texto=(r.texto or "").strip() or None, traspaso=motivo,
                                       lo_pidio=llamada.argumentos.get("el_cliente_lo_pidio") is True)
            resultado = gateway.ejecutar(llamada.nombre, llamada.argumentos)
            mensajes.append({"role": "tool", "tool_call_id": llamada.id, "content": resultado.a_texto()})

    log.warning("El agente %s agotó %s pasos sin responder", gateway.contexto.agente, max_pasos)
    return ResultadoAgente(traspaso="El agente no logró resolver en el máximo de pasos")
