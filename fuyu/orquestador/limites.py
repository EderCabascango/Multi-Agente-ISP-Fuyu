"""Límite de mensajes por número de cliente (anti-spam y control de gasto): por minuto y por día.

Con Redis el conteo es compartido entre procesos; sin Redis (dev) vive en memoria del proceso.
"""

import threading
import time
from collections import defaultdict

PERMITIDO, AVISAR, IGNORAR = "permitido", "avisar", "ignorar"


class Limitador:
    def __init__(self, por_minuto: int, por_dia: int, redis=None, reloj=time.time):
        self.por_minuto, self.por_dia = por_minuto, por_dia
        self._r = redis
        self._reloj = reloj
        self._local: dict[str, tuple[int, float]] = defaultdict(lambda: (0, 0.0))
        self._candado = threading.Lock()

    def _contar(self, clave: str, ttl: int) -> int:
        if self._r is not None:
            n = self._r.incr(clave)
            if n == 1:
                self._r.expire(clave, ttl)
            return n
        with self._candado:
            n, vence = self._local[clave]
            if self._reloj() > vence:
                n, vence = 0, self._reloj() + ttl
            self._local[clave] = (n + 1, vence)
            return n + 1

    def revisar(self, tenant_id: int, telefono: str) -> str:
        """PERMITIDO; AVISAR la primera vez que se pasa (se le explica una vez); IGNORAR el resto de esa ventana."""
        ahora = int(self._reloj())
        for ventana, tope, ttl in ((f"min:{ahora // 60}", self.por_minuto, 120), (f"dia:{ahora // 86400}", self.por_dia, 90000)):
            n = self._contar(f"fuyu:lim:{tenant_id}:{telefono}:{ventana}", ttl)
            if n == tope + 1:
                return AVISAR
            if n > tope:
                return IGNORAR
        return PERMITIDO
