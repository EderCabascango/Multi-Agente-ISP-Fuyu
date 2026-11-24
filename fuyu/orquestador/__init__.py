"""Orquestador de agentes (P3): router de intención, grafo LangGraph, traspaso a humano y trazas."""

from functools import lru_cache

from fuyu.nucleo.config import get_settings
from fuyu.orquestador.orquestador import Orquestador


@lru_cache
def orquestador_de_plataforma() -> Orquestador | None:
    """El orquestador real, o None si no hay clave del LLM (dev): entonces el bot solo hace eco."""
    from fuyu.orquestador import trazas
    from fuyu.orquestador.llm import ModeloOpenAI

    s = get_settings()
    if not s.llm_configurado:
        return None
    return Orquestador(ModeloOpenAI(s, trazar=trazas.activas()), settings=s)


__all__ = ["Orquestador", "orquestador_de_plataforma"]
