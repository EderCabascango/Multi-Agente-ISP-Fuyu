"""Definición de una herramienta y del resultado que ve el modelo."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from fuyu.erp.cliente import ClienteErp
    from fuyu.gateway.gateway import Contexto


class Entrada(BaseModel):
    """Argumentos que el MODELO puede dar. `extra=forbid`: si intenta pasar un campo que la plataforma
    controla (p. ej. `cliente_id`), la llamada se rechaza en vez de ignorarlo en silencio."""

    model_config = ConfigDict(extra="forbid")


class SinArgumentos(Entrada):
    pass


class ErrorHerramienta(Exception):
    """Fallo esperado de una herramienta; `codigo` y `mensaje` se devuelven al modelo."""

    def __init__(self, codigo: str, mensaje: str):
        super().__init__(mensaje)
        self.codigo = codigo
        self.mensaje = mensaje


@dataclass(frozen=True)
class Herramienta:
    nombre: str
    descripcion: str
    entrada: type[Entrada]
    agentes: frozenset[str]
    ejecutar: Callable[["ClienteErp", Any, "Contexto"], Any]
    escribe: bool = False
    requiere_cliente: bool = False
    usa_erp: bool = True  # False: no necesita el ERP del ISP (p. ej. buscar en sus documentos)
    externos: tuple[str, ...] = ()  # campos de la respuesta con texto de terceros: el asistente interno los recibe delimitados
    permiso: str | None = None  # permiso del usuario del ERP que exige (solo el asistente interno)
    # Nivel de verificación de quien escribe que exige («basica»: cédula; «fuerte»: código por WhatsApp). None = ninguno.
    nivel_minimo: str | None = None

    def esquema(self) -> dict[str, Any]:
        """Descripción en el formato de herramientas de los LLM (nombre, descripción, JSON Schema)."""
        esquema = self.entrada.model_json_schema()
        esquema.pop("title", None)
        return {"name": self.nombre, "description": self.descripcion, "input_schema": esquema}


@dataclass(frozen=True)
class Resultado:
    ok: bool
    datos: Any = None
    codigo: str | None = None
    mensaje: str | None = None

    def a_texto(self) -> str:
        """Lo que se le devuelve al modelo como resultado de la herramienta."""
        if self.ok:
            return json.dumps({"ok": True, "datos": self.datos}, ensure_ascii=False, default=str)
        return json.dumps({"ok": False, "error": self.codigo, "mensaje": self.mensaje}, ensure_ascii=False)
