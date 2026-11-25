"""Cola confiable con particiones sobre listas de Redis.

- Un mensaje se mueve de `cola:p` a `proceso:p` (LMOVE, atómico) y solo se borra al confirmarlo: si el worker muere,
  al arrancar devuelve lo que tenía a medias a la cola.
- Un cliente (ISP + teléfono) cae siempre en la misma partición y cada partición la atiende un solo hilo: sus mensajes
  se procesan en el orden en que llegaron. Más particiones = más clientes en paralelo.
- Un fallo reencola el mensaje al frente (conserva el orden) con un contador de intentos; al agotarlos va a `muertos`.
"""

import hashlib
import json
import logging
from typing import Any

import redis

log = logging.getLogger(__name__)


class ColaRedis:
    def __init__(self, cliente: "redis.Redis", particiones: int = 4, max_intentos: int = 3, prefijo: str = "fuyu"):
        self._r = cliente
        self.particiones = particiones
        self.max_intentos = max_intentos
        self._p = prefijo

    @classmethod
    def desde_url(cls, url: str, particiones: int, max_intentos: int) -> "ColaRedis":
        return cls(redis.Redis.from_url(url, decode_responses=True, socket_timeout=5, socket_connect_timeout=5),
                   particiones, max_intentos)

    # ---- claves ----
    def _cola(self, p: int) -> str:
        return f"{self._p}:cola:{p}"

    def _proceso(self, p: int) -> str:
        return f"{self._p}:proceso:{p}"

    @property
    def _muertos(self) -> str:
        return f"{self._p}:muertos"

    def particion_de(self, clave: str) -> int:
        return int(hashlib.sha1(clave.encode()).hexdigest(), 16) % self.particiones

    # ---- productor ----
    def encolar(self, clave_cliente: str, carga: dict[str, Any]) -> int:
        """Encola `carga` en la partición del cliente. Devuelve la partición."""
        p = self.particion_de(clave_cliente)
        self._r.rpush(self._cola(p), json.dumps({"intentos": 0, "carga": carga}, ensure_ascii=False, default=str))
        return p

    # ---- consumidor ----
    def recuperar(self, p: int) -> int:
        """Al arrancar: lo que quedó a medias vuelve al frente de la cola, en su orden."""
        n = 0
        while self._r.lmove(self._proceso(p), self._cola(p), "RIGHT", "LEFT"):
            n += 1
        if n:
            log.warning("Partición %s: %s mensajes recuperados de un worker anterior", p, n)
        return n

    def tomar(self, p: int) -> tuple[str, dict[str, Any]] | None:
        """Siguiente mensaje de la partición (sin esperar) o None. Hay que confirmarlo o fallarlo."""
        crudo = self._r.lmove(self._cola(p), self._proceso(p), "LEFT", "RIGHT")
        return (crudo, json.loads(crudo)) if crudo else None

    def confirmar(self, p: int, crudo: str) -> None:
        self._r.lrem(self._proceso(p), 1, crudo)

    def fallar(self, p: int, crudo: str, error: str) -> bool:
        """Reencola con un intento más; True si se agotaron los intentos y pasó a `muertos`."""
        item = json.loads(crudo)
        item["intentos"] += 1
        item["error"] = error[:500]
        tx = self._r.pipeline(transaction=True)  # atómico: nunca queda en ambos sitios ni en ninguno
        tx.lrem(self._proceso(p), 1, crudo)
        muerto = item["intentos"] >= self.max_intentos
        if muerto:
            tx.rpush(self._muertos, json.dumps(item, ensure_ascii=False, default=str))
        else:
            tx.lpush(self._cola(p), json.dumps(item, ensure_ascii=False, default=str))
        tx.execute()
        return muerto

    # ---- operación ----
    def estado(self) -> dict[str, Any]:
        return {
            "particiones": self.particiones,
            "pendientes": sum(self._r.llen(self._cola(p)) for p in range(self.particiones)),
            "en_proceso": sum(self._r.llen(self._proceso(p)) for p in range(self.particiones)),
            "muertos": self._r.llen(self._muertos),
        }

    def muertos(self, limite: int = 50) -> list[dict[str, Any]]:
        return [json.loads(x) for x in self._r.lrange(self._muertos, 0, limite - 1)]

    def reencolar_muertos(self, clave_de: Any) -> int:
        """Devuelve a la cola los mensajes muertos (tras arreglar la causa). `clave_de(carga)` da el cliente."""
        n = 0
        while (crudo := self._r.lpop(self._muertos)):
            item = json.loads(crudo)
            item["intentos"] = 0
            self._r.rpush(self._cola(self.particion_de(clave_de(item["carga"]))), json.dumps(item, ensure_ascii=False))
            n += 1
        return n

    def responde(self) -> bool:
        try:
            return bool(self._r.ping())
        except redis.RedisError:
            return False
