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
def llm_de_plataforma():
    """El cliente del LLM (OpenAI/Azure), o None si no hay clave."""
    from fuyu.orquestador import trazas
    from fuyu.orquestador.llm import ModeloOpenAI

    s = get_settings()
    return ModeloOpenAI(s, trazar=trazas.activas()) if s.llm_configurado else None


@lru_cache
def orquestador_de_plataforma() -> "Orquestador | None":
    """El orquestador real, o None si no hay clave del LLM (dev): entonces el bot solo hace eco."""
    from fuyu.orquestador.orquestador import Orquestador

    from fuyu.cola import get_cola
    from fuyu.orquestador.limites import Limitador

    llm, s, cola = llm_de_plataforma(), get_settings(), get_cola()
    if llm is None:
        return None
    # Con Redis el límite por número vale para todos los workers; sin él, solo para este proceso.
    limitador = Limitador(s.limite_mensajes_por_minuto, s.limite_mensajes_por_dia, redis=cola._r if cola else None)
    return Orquestador(llm, settings=s, limitador=limitador)
