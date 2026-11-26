"""Modelo falso: responde lo que el test le dicta, sin red, y recuerda qué se le preguntó."""

import json
from typing import Any

from fuyu.orquestador.llm import LlamadaHerramienta, RespuestaLLM


def clasif(intencion: str, confianza: float = 0.95, enojo: bool = False, motivo: str = "") -> RespuestaLLM:
    return RespuestaLLM(texto=json.dumps(
        {"intencion": intencion, "confianza": confianza, "enojo": enojo, "motivo": motivo,
         "pide_persona": intencion == "humano"}))


def dice(texto: str) -> RespuestaLLM:
    return RespuestaLLM(texto=texto)


def llama(nombre: str, argumentos: dict | None = None, id: str = "call-1") -> RespuestaLLM:
    return RespuestaLLM(herramientas=[LlamadaHerramienta(id, nombre, argumentos or {})])


def embedding_falso(texto: str, dim: int = 1536) -> list[float]:
    """Bolsa de palabras con hash, normalizada: textos que comparten palabras quedan cerca (sin red ni costo)."""
    import hashlib
    import math
    import re
    import unicodedata

    v = [0.0] * dim
    sin = "".join(c for c in unicodedata.normalize("NFD", texto.lower()) if unicodedata.category(c) != "Mn")
    for palabra in re.findall(r"[a-z0-9]{3,}", sin):
        v[int(hashlib.md5(palabra.encode()).hexdigest(), 16) % dim] += 1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


class ModeloFalso:
    def __init__(self, pequeno: list[RespuestaLLM] | None = None, grande: list[RespuestaLLM] | None = None,
                 transcripciones: list[str | Exception] | None = None, tokens: tuple[int, int] = (0, 0)):
        self.tokens = tokens  # (entrada, salida) que "gasta" cada llamada a completar
        self.guion = {"pequeno": list(pequeno or []), "grande": list(grande or [])}
        self.transcripciones = list(transcripciones or [])
        self.audios: list[tuple[int, str]] = []  # lo que se pidió transcribir: (bytes, mime)
        self.llamadas: list[dict[str, Any]] = []

    def embeber(self, textos: list[str]) -> list[list[float]]:
        return [embedding_falso(t) for t in textos]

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
        r = self.guion[tamano].pop(0)
        if self.tokens != (0, 0) and not r.tokens_entrada:
            r = RespuestaLLM(texto=r.texto, herramientas=r.herramientas, tokens_entrada=self.tokens[0], tokens_salida=self.tokens[1])
        return r

    def de(self, tamano: str) -> list[dict[str, Any]]:
        return [c for c in self.llamadas if c["tamano"] == tamano]
