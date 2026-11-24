"""Generador de links de reunión, detrás de una interfaz para poder cambiar Jitsi por Zoom o Daily."""

import secrets
import string
from typing import Protocol

from fuyu.nucleo.config import get_settings


class GeneradorLinks(Protocol):
    def generar(self) -> str:
        """Devuelve una URL única de reunión. No debe incluir datos del cliente."""
        ...


class JitsiGenerador:
    """https://meet.jit.si/fuyu-<12 caracteres aleatorios>. Sin el nombre del cliente en la URL."""

    _alfabeto = string.ascii_lowercase + string.digits
    largo = 12  # 36^12 ≈ 4,7·10^18 combinaciones: imposible de adivinar

    def __init__(self, base_url: str = "https://meet.jit.si", prefijo: str = "fuyu"):
        self.base_url = base_url.rstrip("/")
        self.prefijo = prefijo

    def generar(self) -> str:
        codigo = "".join(secrets.choice(self._alfabeto) for _ in range(self.largo))
        return f"{self.base_url}/{self.prefijo}-{codigo}"


def get_generador() -> GeneradorLinks:
    s = get_settings()
    return JitsiGenerador(s.meet_base_url, s.meet_prefijo)
