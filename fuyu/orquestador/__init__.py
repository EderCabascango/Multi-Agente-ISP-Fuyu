"""Orquestador de agentes (P3): router de intención, grafo LangGraph, traspaso a humano y trazas.

Los nombres públicos se cargan al usarlos: los agentes importan `fuyu.orquestador.llm` y el orquestador importa a
los agentes, y una carga inmediata crearía un ciclo.
"""

from functools import lru_cache
from typing import TYPE_CHECKING

from fuyu.nucleo.config import get_settings

if TYPE_CHECKING:
    from fuyu.orquestador.orquestador import Orquestador


def __getattr__(nombre: str):
    if nombre == "Orquestador":
        from fuyu.orquestador.orquestador import Orquestador

        return Orquestador
    raise AttributeError(nombre)


@lru_cache
def orquestador_de_plataforma() -> "Orquestador | None":
    """El orquestador real, o None si no hay clave del LLM (dev): entonces el bot solo hace eco."""
    from fuyu.orquestador import trazas
    from fuyu.orquestador.llm import ModeloOpenAI
    from fuyu.orquestador.orquestador import Orquestador

    s = get_settings()
    if not s.llm_configurado:
        return None
    return Orquestador(ModeloOpenAI(s, trazar=trazas.activas()), settings=s)
