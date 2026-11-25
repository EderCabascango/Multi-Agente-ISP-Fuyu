"""Acceso al LLM detrás de una interfaz: el orquestador no sabe qué proveedor hay debajo.

Los mensajes usan el formato de chat de OpenAI (role/content/tool_calls). Hay dos tamaños: el pequeño clasifica
la intención y el grande razona y usa herramientas. Con Langfuse configurado cada llamada se traza sola
(modelo, tokens y costo) como hija de la traza del mensaje.
"""

import base64
import json
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from fuyu.nucleo.config import Settings

Tamano = Literal["pequeno", "grande"]


@dataclass(frozen=True)
class LlamadaHerramienta:
    id: str
    nombre: str
    argumentos: dict[str, Any]


@dataclass
class RespuestaLLM:
    texto: str | None = None
    herramientas: list[LlamadaHerramienta] = field(default_factory=list)
    tokens_entrada: int = 0
    tokens_salida: int = 0

    def como_mensaje(self) -> dict[str, Any]:
        """El turno del asistente para devolverlo al modelo en la siguiente vuelta."""
        m: dict[str, Any] = {"role": "assistant", "content": self.texto}
        if self.herramientas:
            m["tool_calls"] = [
                {"id": h.id, "type": "function",
                 "function": {"name": h.nombre, "arguments": json.dumps(h.argumentos, ensure_ascii=False)}}
                for h in self.herramientas
            ]
        return m


class ModeloLLM(Protocol):
    def completar(
        self, *, tamano: Tamano, mensajes: list[dict[str, Any]], herramientas: list[dict[str, Any]] | None = None,
        json_estricto: bool = False,
    ) -> RespuestaLLM: ...

    def transcribir(self, contenido: bytes, mime: str) -> str:
        """Nota de voz a texto (español)."""
        ...

    def embeber(self, textos: list[str]) -> list[list[float]]:
        """Un vector por texto (para la base de conocimiento)."""
        ...


_EXTENSION = {"audio/ogg": "ogg", "audio/mpeg": "mp3", "audio/mp4": "m4a", "audio/aac": "m4a", "audio/webm": "webm",
              "audio/wav": "wav"}


def mensaje_con_imagen(texto: str, contenido: bytes, mime: str) -> dict[str, Any]:
    """Un turno de usuario con texto e imagen (visión), en el formato de chat de OpenAI."""
    url = f"data:{mime};base64,{base64.b64encode(contenido).decode()}"
    return {"role": "user", "content": [{"type": "text", "text": texto}, {"type": "image_url", "image_url": {"url": url}}]}


def a_formato_openai(esquemas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Del esquema del gateway (name, description, input_schema) al de herramientas de OpenAI."""
    return [
        {"type": "function",
         "function": {"name": e["name"], "description": e["description"], "parameters": e["input_schema"]}}
        for e in esquemas
    ]


class ModeloOpenAI:
    """OpenAI, Azure OpenAI o cualquier endpoint compatible. Reintenta solo ante errores transitorios."""

    def __init__(self, settings: Settings, trazar: bool):
        if trazar:  # mismo cliente, pero cada llamada queda en Langfuse
            from langfuse.openai import AzureOpenAI, OpenAI
        else:
            from openai import AzureOpenAI, OpenAI
        if settings.azure_openai_endpoint:
            self._cliente = AzureOpenAI(
                api_key=settings.openai_api_key, azure_endpoint=settings.azure_openai_endpoint,
                api_version=settings.azure_openai_api_version, timeout=settings.llm_timeout_s, max_retries=2)
        else:
            self._cliente = OpenAI(
                api_key=settings.openai_api_key, base_url=settings.openai_base_url or None,
                timeout=settings.llm_timeout_s, max_retries=2)
        self._modelos = {"pequeno": settings.llm_modelo_pequeno, "grande": settings.llm_modelo_grande}
        self._modelo_transcripcion = settings.llm_modelo_transcripcion
        self._modelo_embeddings = settings.llm_modelo_embeddings

    def embeber(self, textos: list[str]) -> list[list[float]]:
        r = self._cliente.embeddings.create(model=self._modelo_embeddings, input=textos)
        return [d.embedding for d in sorted(r.data, key=lambda d: d.index)]

    def transcribir(self, contenido: bytes, mime: str) -> str:
        base = mime.split(";")[0].strip().lower()  # "audio/ogg; codecs=opus" -> "audio/ogg"
        r = self._cliente.audio.transcriptions.create(
            model=self._modelo_transcripcion, file=(f"audio.{_EXTENSION.get(base, 'ogg')}", contenido, base), language="es")
        return r.text

    def completar(self, *, tamano, mensajes, herramientas=None, json_estricto=False) -> RespuestaLLM:
        args: dict[str, Any] = {"model": self._modelos[tamano], "messages": mensajes}
        if herramientas:
            args["tools"] = herramientas
        if json_estricto:
            args["response_format"] = {"type": "json_object"}
        r = self._cliente.chat.completions.create(**args)
        msg, uso = r.choices[0].message, getattr(r, "usage", None)
        return RespuestaLLM(
            tokens_entrada=getattr(uso, "prompt_tokens", 0) or 0, tokens_salida=getattr(uso, "completion_tokens", 0) or 0,
            texto=msg.content,
            herramientas=[LlamadaHerramienta(c.id, c.function.name, _argumentos(c.function.arguments))
                          for c in (msg.tool_calls or [])],
        )


def _argumentos(crudo: str | None) -> dict[str, Any]:
    try:
        datos = json.loads(crudo or "{}")
    except ValueError:
        return {"_json_invalido": (crudo or "")[:200]}  # el gateway lo rechaza como argumentos inválidos
    return datos if isinstance(datos, dict) else {"_json_invalido": str(datos)[:200]}
