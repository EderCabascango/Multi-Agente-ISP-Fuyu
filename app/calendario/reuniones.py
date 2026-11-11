"""Generador de links de reunión, detrás de una interfaz para poder cambiar Jitsi por Zoom o Daily."""

import re
import secrets
import string
import unicodedata
from typing import Protocol

from app.config import get_settings


class GeneradorLinks(Protocol):
    def generar(self, referencia: str) -> str:
        """Devuelve una URL única de reunión. `referencia` suele ser el nombre del lead."""
        ...


def slugify(texto: str, largo_max: int = 30) -> str:
    texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    texto = re.sub(r"[^a-z0-9]+", "-", texto.lower()).strip("-")
    return texto[:largo_max].strip("-")


class JitsiGenerador:
    _alfabeto = string.ascii_lowercase + string.digits

    def __init__(self, base_url: str = "https://meet.jit.si", prefijo: str = "fuyu"):
        self.base_url = base_url.rstrip("/")
        self.prefijo = prefijo

    def generar(self, referencia: str) -> str:
        slug = slugify(referencia or "") or "reunion"
        aleatorio = "".join(secrets.choice(self._alfabeto) for _ in range(10))
        return f"{self.base_url}/{self.prefijo}-{slug}-{aleatorio}"


def get_generador() -> GeneradorLinks:
    s = get_settings()
    return JitsiGenerador(s.meet_base_url, s.meet_prefijo)
