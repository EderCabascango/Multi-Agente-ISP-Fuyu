"""Definición de un módulo de agente enchufable a la plataforma."""

from dataclasses import dataclass, field

from fastapi import APIRouter


@dataclass(frozen=True)
class ModuloAgente:
    """Lo que un agente aporta a la plataforma. Habilitarlo o no es un asunto de configuración."""

    nombre: str
    descripcion: str
    routers: list[APIRouter] = field(default_factory=list)
    # Excepciones de dominio -> (código HTTP). Se registran en la app al habilitar el módulo.
    errores_http: dict[type[Exception], int] = field(default_factory=dict)
