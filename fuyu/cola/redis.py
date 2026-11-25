"""Cola confiable con particiones sobre Redis y reintentos diferidos por cliente.

- Un mensaje se mueve de `cola:p` a `proceso:p` (LMOVE, atómico) y solo se borra al confirmarlo: si el worker muere,
  al arrancar devuelve lo que tenía a medias a la cola.
- Un cliente (ISP + teléfono) cae siempre en la misma partición y cada partición la lee un solo hilo: sus mensajes
  se procesan en el orden en que llegaron.
- **Sin bloqueo de cabecera:** un mensaje que falla NO vuelve al frente de la partición (eso detendría a todos los demás
  clientes de esa partición). Va a `diferidos:p` (un zset con la hora del próximo intento, con retroceso exponencial) y
  el cliente queda «en espera»: sus mensajes siguientes se apartan al mismo zset, detrás del que falló, para no
  desordenarlos. Los demás clientes siguen fluyendo. Cuando vence el plazo, el cliente retoma por su primer mensaje.
- Tras `max_intentos` el mensaje va a `muertos` y el cliente sigue con sus siguientes mensajes.
"""

import hashlib
import json
import logging
import time
from typing import Any

import redis

log = logging.getLogger(__name__)
RETROCESO_MAXIMO = 300.0  # segundos


class ColaRedis:
    def __init__(self, cliente: "redis.Redis", particiones: int = 4, max_intentos: int = 3, prefijo: str = "fuyu",
                 retroceso: float = 2.0, reloj=time.time):
        self._r = cliente
        self.particiones = particiones
        self.max_intentos = max_intentos
        self.retroceso = retroceso  # base del retroceso exponencial entre intentos
        self._p = prefijo
        self._reloj = reloj

    @classmethod
    def desde_url(cls, url: str, particiones: int, max_intentos: int, retroceso: float = 2.0) -> "ColaRedis":
        return cls(redis.Redis.from_url(url, decode_responses=True, socket_timeout=5, socket_connect_timeout=5),
                   particiones, max_intentos, retroceso=retroceso)

    # ---- claves ----
    def _cola(self, p: int) -> str:
        return f"{self._p}:cola:{p}"

    def _proceso(self, p: int) -> str:
        return f"{self._p}:proceso:{p}"

    def _diferidos(self, p: int) -> str:
        return f"{self._p}:diferidos:{p}"

    def _espera(self, p: int) -> str:  # cliente -> cuántos mensajes suyos están diferidos (en espera)
        return f"{self._p}:espera:{p}"

    def _en_vuelo(self, p: int) -> str:  # clientes cuyo mensaje diferido ya salió del zset y está en cola o procesándose
        return f"{self._p}:en_vuelo:{p}"

    @property
    def _muertos(self) -> str:
        return f"{self._p}:muertos"

    def particion_de(self, clave: str) -> int:
        return int(hashlib.sha1(clave.encode()).hexdigest(), 16) % self.particiones

    @staticmethod
    def _ser(item: dict[str, Any]) -> str:
        return json.dumps(item, ensure_ascii=False, default=str)

    # ---- productor ----
    def encolar(self, clave_cliente: str, carga: dict[str, Any]) -> int:
        """Encola `carga` en la partición del cliente. Devuelve la partición."""
        p = self.particion_de(clave_cliente)
        self._r.rpush(self._cola(p), self._ser({"intentos": 0, "clave": clave_cliente, "carga": carga}))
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

    def _promover_vencidos(self, p: int) -> None:
        """Los diferidos cuyo plazo venció vuelven al frente de la cola, de a UNO por cliente.

        Si se promovieran todos los de un cliente y el primero volviera a fallar, los siguientes ya habrían pasado
        delante de él. El cliente queda «en vuelo» hasta que ese mensaje se confirma, se reintenta o muere."""
        vencidos = self._r.zrangebyscore(self._diferidos(p), "-inf", self._reloj())
        elegidos, clientes = [], set()
        for crudo in vencidos:  # ya vienen por puntaje: el primero de cada cliente es el que le toca
            clave = json.loads(crudo).get("clave", "")
            if clave in clientes or self._r.sismember(self._en_vuelo(p), clave):
                continue
            clientes.add(clave)
            elegidos.append((crudo, clave))
        if not elegidos:
            return
        tx = self._r.pipeline(transaction=True)
        for crudo, clave in reversed(elegidos):  # LPUSH invierte: el de menor puntaje queda primero
            tx.zrem(self._diferidos(p), crudo)
            tx.sadd(self._en_vuelo(p), clave)
            tx.lpush(self._cola(p), crudo)
        tx.execute()

    def _puntaje_tras(self, p: int, clave: str, minimo: float) -> float:
        """Puntaje para un mensaje de `clave` que debe ir después de todos los suyos que ya están diferidos."""
        ultimo = minimo
        for crudo, puntaje in self._r.zrange(self._diferidos(p), 0, -1, withscores=True):
            if json.loads(crudo).get("clave") == clave:
                ultimo = max(ultimo, puntaje)
        return ultimo + 0.001

    def tomar(self, p: int) -> tuple[str, dict[str, Any]] | None:
        """Siguiente mensaje procesable de la partición (sin esperar) o None. Hay que confirmarlo o fallarlo.

        Un mensaje nuevo de un cliente que está en espera no se procesa: se aparta detrás de los suyos."""
        self._promover_vencidos(p)
        while (crudo := self._r.lmove(self._cola(p), self._proceso(p), "LEFT", "RIGHT")):
            item = json.loads(crudo)
            clave = item.get("clave", "")
            if item.get("diferido") or not int(self._r.hget(self._espera(p), clave) or 0):
                return crudo, item
            item["diferido"] = True  # el cliente está en espera: este mensaje espera detrás de los suyos
            tx = self._r.pipeline(transaction=True)
            tx.lrem(self._proceso(p), 1, crudo)
            tx.zadd(self._diferidos(p), {self._ser(item): self._puntaje_tras(p, clave, self._reloj())})
            tx.hincrby(self._espera(p), clave, 1)
            tx.execute()
        return None

    def confirmar(self, p: int, crudo: str) -> None:
        item = json.loads(crudo)
        tx = self._r.pipeline(transaction=True)
        tx.lrem(self._proceso(p), 1, crudo)
        if item.get("diferido"):
            tx.srem(self._en_vuelo(p), item.get("clave", ""))
        tx.execute()
        if item.get("diferido"):
            self._liberar_espera(p, item.get("clave", ""))

    def _liberar_espera(self, p: int, clave: str) -> None:
        if self._r.hincrby(self._espera(p), clave, -1) <= 0:
            self._r.hdel(self._espera(p), clave)

    def fallar(self, p: int, crudo: str, error: str) -> bool:
        """El mensaje falló: se difiere con retroceso (sin frenar a los demás clientes). True si pasó a `muertos`."""
        item = json.loads(crudo)
        clave = item.get("clave", "")
        estaba_en_espera = bool(item.get("diferido"))
        item["intentos"] += 1
        item["error"] = error[:500]
        tx = self._r.pipeline(transaction=True)  # atómico: nunca queda en ambos sitios ni en ninguno
        tx.lrem(self._proceso(p), 1, crudo)
        tx.srem(self._en_vuelo(p), clave)  # ya no está en vuelo: sus siguientes esperan detrás de este reintento
        if item["intentos"] >= self.max_intentos:
            tx.rpush(self._muertos, self._ser(item))
            tx.execute()
            if estaba_en_espera:
                self._liberar_espera(p, clave)
            return True
        item["diferido"] = True
        vence = self._reloj() + min(self.retroceso * 2 ** (item["intentos"] - 1), RETROCESO_MAXIMO)
        tx.zadd(self._diferidos(p), {self._ser(item): vence})
        if not estaba_en_espera:
            tx.hincrby(self._espera(p), clave, 1)
        tx.execute()
        self._reordenar_siguientes(p, clave, vence, self._ser(item))
        return False

    def _reordenar_siguientes(self, p: int, clave: str, vence: float, cabeza: str) -> None:
        """Los mensajes del mismo cliente que esperaban detrás pasan a vencer después del que acaba de fallar."""
        otros = [(c, s) for c, s in self._r.zrange(self._diferidos(p), 0, -1, withscores=True)
                 if c != cabeza and json.loads(c).get("clave") == clave]
        if not otros:
            return
        tx = self._r.pipeline(transaction=True)
        for i, (crudo, _) in enumerate(sorted(otros, key=lambda x: x[1]), start=1):
            tx.zadd(self._diferidos(p), {crudo: vence + 0.001 * i})
        tx.execute()

    # ---- operación ----
    def estado(self) -> dict[str, Any]:
        rango = range(self.particiones)
        return {
            "particiones": self.particiones,
            "pendientes": sum(self._r.llen(self._cola(p)) for p in rango),
            "en_proceso": sum(self._r.llen(self._proceso(p)) for p in rango),
            "diferidos": sum(self._r.zcard(self._diferidos(p)) for p in rango),
            "muertos": self._r.llen(self._muertos),
        }

    def muertos(self, limite: int = 50) -> list[dict[str, Any]]:
        return [json.loads(x) for x in self._r.lrange(self._muertos, 0, limite - 1)]

    def reencolar_muertos(self, clave_de: Any) -> int:
        """Devuelve a la cola los mensajes muertos (tras arreglar la causa). `clave_de(carga)` da el cliente."""
        n = 0
        while (crudo := self._r.lpop(self._muertos)):
            item = json.loads(crudo)
            item.update(intentos=0, diferido=False, clave=item.get("clave") or clave_de(item["carga"]))
            self._r.rpush(self._cola(self.particion_de(item["clave"])), self._ser(item))
            n += 1
        return n

    def responde(self) -> bool:
        try:
            return bool(self._r.ping())
        except redis.RedisError:
            return False
