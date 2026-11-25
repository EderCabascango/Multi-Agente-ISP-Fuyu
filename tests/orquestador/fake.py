"""Modelo falso: responde lo que el test le dicta, sin red, y recuerda qué se le preguntó."""

import json
from typing import Any

from fuyu.orquestador.llm import LlamadaHerramienta, RespuestaLLM


def clasif(intencion: str, confianza: float = 0.95, enojo: bool = False, motivo: str = "") -> RespuestaLLM:
    return RespuestaLLM(texto=json.dumps(
        {"intencion": intencion, "confianza": confianza, "enojo": enojo, "motivo": motivo}))


def dice(texto: str) -> RespuestaLLM:
    return RespuestaLLM(texto=texto)


def llama(nombre: str, argumentos: dict | None = None, id: str = "call-1") -> RespuestaLLM:
    return RespuestaLLM(herramientas=[LlamadaHerramienta(id, nombre, argumentos or {})])


class ModeloFalso:
    def __init__(self, pequeno: list[RespuestaLLM] | None = None, grande: list[RespuestaLLM] | None = None,
                 transcripciones: list[str | Exception] | None = None):
        self.guion = {"pequeno": list(pequeno or []), "grande": list(grande or [])}
        self.transcripciones = list(transcripciones or [])
        self.audios: list[tuple[int, str]] = []  # lo que se pidió transcribir: (bytes, mime)
        self.llamadas: list[dict[str, Any]] = []

    def transcribir(self, contenido: bytes, mime: str) -> str:
        self.audios.append((len(contenido), mime))
        t = self.transcripciones.pop(0)
        if isinstance(t, Exception):
            raise t
        return t

    def completar(self, *, tamano, mensajes, herramientas=None, json_estricto=False) -> RespuestaLLM:
        self.llamadas.append({"tamano": tamano, "mensajes": [dict(m) for m in mensajes], "herramientas": herramientas})
        if not self.guion[tamano]:
            raise AssertionError(f"El test no previó una llamada al modelo {tamano}")
        return self.guion[tamano].pop(0)

    def de(self, tamano: str) -> list[dict[str, Any]]:
        return [c for c in self.llamadas if c["tamano"] == tamano]
