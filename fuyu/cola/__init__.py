"""Cola de mensajes entrantes sobre Redis.

El webhook solo valida y encola (responde a Meta en milisegundos); los workers procesan. Sin REDIS_URL (desarrollo)
el webhook sigue procesando en el mismo proceso.
"""

from functools import lru_cache

from fuyu.cola.redis import ColaRedis
from fuyu.nucleo.config import get_settings

__all__ = ["ColaRedis", "get_cola"]


@lru_cache
def _cola_de_plataforma() -> ColaRedis | None:
    s = get_settings()
    return ColaRedis.desde_url(s.redis_url, s.cola_particiones, s.cola_max_intentos, s.cola_retroceso_s) if s.redis_url else None


def get_cola() -> ColaRedis | None:
    """Dependencia de FastAPI; los tests la reemplazan."""
    return _cola_de_plataforma()
