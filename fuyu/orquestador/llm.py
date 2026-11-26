"""Acceso al LLM detrás de una interfaz: el orquestador no sabe qué proveedor hay debajo.

Los mensajes usan el formato de chat de OpenAI (role/content/tool_calls). Hay dos tamaños: el pequeño clasifica
la intención y el grande razona y usa herramientas. Con Langfuse configurado cada llamada se traza sola
(modelo, tokens y costo) como hija de la traza del mensaje.
"""

import base64
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from openai import BadRequestError, RateLimitError

from fuyu.nucleo.config import Settings

log = logging.getLogger(__name__)

CORREGIR_LLAMADA = ("Tu llamada a una herramienta fue rechazada por datos incompletos. No llames herramientas ahora: responde al "
                    "cliente en una frase y, si te falta un dato, pídeselo.")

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
        # Los embeddings pueden venir de otro proveedor (Ollama local) que el chat (Groq, OpenAI...).
        self._cliente_embeddings = (
            OpenAI(api_key=settings.embeddings_api_key or "sin-clave", base_url=settings.embeddings_base_url,
                   timeout=settings.llm_timeout_s, max_retries=2)
            if settings.embeddings_base_url else self._cliente)
        self._modelos = {"pequeno": settings.llm_modelo_pequeno, "grande": settings.llm_modelo_grande}
        self._modelo_vision = settings.llm_modelo_vision
        self._modelo_respaldo = settings.llm_modelo_respaldo
        self._modelo_transcripcion = settings.llm_modelo_transcripcion
        self._modelo_embeddings = settings.llm_modelo_embeddings

    def embeber(self, textos: list[str]) -> list[list[float]]:
        from fuyu.conocimiento.modelos import DIMENSIONES
        r = self._cliente_embeddings.embeddings.create(model=self._modelo_embeddings, input=textos)
        vectores = [d.embedding for d in sorted(r.data, key=lambda d: d.index)]
        return [_ajustar_dimension(v, DIMENSIONES) for v in vectores]

    def transcribir(self, contenido: bytes, mime: str) -> str:
        base = mime.split(";")[0].strip().lower()  # "audio/ogg; codecs=opus" -> "audio/ogg"
        r = self._cliente.audio.transcriptions.create(
            model=self._modelo_transcripcion, file=(f"audio.{_EXTENSION.get(base, 'ogg')}", contenido, base), language="es")
        return r.text

    def _crear(self, args: dict[str, Any], puede_respaldar: bool):
        if not (self._modelo_respaldo and puede_respaldar):
            return self._cliente.chat.completions.create(**args)
        try:
            return self._cliente.with_options(max_retries=0).chat.completions.create(**args)
        except RateLimitError:
            log.warning("Modelo %s saturado: se usa %s", args["model"], self._modelo_respaldo)
            return self._cliente.chat.completions.create(**{**args, "model": self._modelo_respaldo})

    def completar(self, *, tamano, mensajes, herramientas=None, json_estricto=False) -> RespuestaLLM:
        modelo = self._modelo_vision if (self._modelo_vision and _lleva_imagen(mensajes)) else self._modelos[tamano]
        args: dict[str, Any] = {"model": modelo, "messages": mensajes}
        if herramientas:
            args["tools"] = herramientas
        if json_estricto:
            args["response_format"] = {"type": "json_object"}
        try:
            r = self._crear(args, puede_respaldar=tamano == "grande" and not _lleva_imagen(mensajes))
        except BadRequestError as e:
            error = str(e).lower()
            if herramientas and "tool" in error:  # p. ej. el modelo llamó una herramienta con un campo vacío
                log.warning("El modelo %s hizo una llamada a herramienta inválida; se le pide responder en texto", modelo)
                r = self._crear({"model": modelo, "messages": [*mensajes, {"role": "system", "content": CORREGIR_LLAMADA}]},
                                puede_respaldar=tamano == "grande")
            elif json_estricto and "json" in error:
                log.warning("El modelo %s no logró generar el JSON pedido", modelo)
                return RespuestaLLM()  # quien llama lo trata como una respuesta inválida, no como una caída
            else:
                raise
        msg, uso = r.choices[0].message, getattr(r, "usage", None)
        return RespuestaLLM(
            tokens_entrada=getattr(uso, "prompt_tokens", 0) or 0, tokens_salida=getattr(uso, "completion_tokens", 0) or 0,
            texto=msg.content,
            herramientas=[LlamadaHerramienta(c.id, c.function.name, _argumentos(c.function.arguments))
                          for c in (msg.tool_calls or [])],
        )


def _lleva_imagen(mensajes: list[dict[str, Any]]) -> bool:
    return any(isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"]) for m in mensajes)


def _ajustar_dimension(v: list[float], dim: int) -> list[float]:
    """Rellena con ceros hasta `dim` (no altera el coseno). Más largo no se puede recortar sin perder información."""
    if len(v) > dim:
        raise ValueError(f"El modelo de embeddings devuelve {len(v)} dimensiones y la base admite {dim}; migre la columna")
    return v + [0.0] * (dim - len(v))


def _argumentos(crudo: str | None) -> dict[str, Any]:
    try:
        datos = json.loads(crudo or "{}")
    except ValueError:
        return {"_json_invalido": (crudo or "")[:200]}  # el gateway lo rechaza como argumentos inválidos
    return datos if isinstance(datos, dict) else {"_json_invalido": str(datos)[:200]}
