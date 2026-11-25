"""Worker de la cola: procesa los mensajes entrantes de WhatsApp.

    python -m fuyu.cola.worker                    # todas las particiones
    python -m fuyu.cola.worker --particiones 0,1  # solo algunas (para repartir entre varios procesos)

Un hilo por partición: dentro de una partición el orden es estricto; entre particiones hay paralelismo.
"""

import argparse
import logging
import signal
import threading

from fuyu.agentes.base import Agente, get_agente
from fuyu.canales.whatsapp.cliente import FabricaClientes, cliente_de_tenant
from fuyu.canales.whatsapp.procesador import procesar_uno
from fuyu.cola import ColaRedis, get_cola
from fuyu.cola.mensajes import mensaje_de
from fuyu.nucleo.db import get_sessionmaker
from fuyu.nucleo.telefonos import TelefonoInvalido

log = logging.getLogger(__name__)


class Worker:
    def __init__(
        self, cola: ColaRedis, agente: Agente, fabrica: FabricaClientes = cliente_de_tenant,
        particiones: list[int] | None = None, espera: float = 0.2,
    ):
        self.cola = cola
        self.agente = agente
        self.fabrica = fabrica
        self.particiones = particiones if particiones is not None else list(range(cola.particiones))
        self.espera = espera  # pausa cuando la partición está vacía

    def procesar(self, p: int, crudo: str, item: dict) -> None:
        """Procesa un mensaje y lo confirma, o lo falla (reintento o `muertos`). Nunca lanza."""
        db = get_sessionmaker()()
        try:
            procesar_uno(db, mensaje_de(item["carga"]), self.agente, self.fabrica, reintento=item["intentos"] > 0)
            self.cola.confirmar(p, crudo)
        except TelefonoInvalido:
            log.warning("Teléfono inválido: se descarta el mensaje")
            self.cola.confirmar(p, crudo)
        except Exception as e:
            db.rollback()
            muerto = self.cola.fallar(p, crudo, repr(e))
            # Sin dormir: el mensaje queda diferido (con retroceso) y el worker sigue con los demás clientes.
            log.exception("Falló el procesamiento (intento %s/%s)%s", item["intentos"] + 1, self.cola.max_intentos,
                          ": pasa a mensajes muertos" if muerto else "; se reintenta más tarde sin frenar a los demás")
        finally:
            db.close()

    def una_vuelta(self, p: int) -> bool:
        """Procesa el siguiente mensaje de la partición. False si no había."""
        tomado = self.cola.tomar(p)
        if tomado is None:
            return False
        self.procesar(p, *tomado)
        return True

    def correr_particion(self, p: int, parar: threading.Event) -> None:
        self.cola.recuperar(p)
        while not parar.is_set():
            try:
                if not self.una_vuelta(p):
                    parar.wait(self.espera)
            except Exception:  # Redis caído, etc.: no matar el hilo
                log.exception("Error en la partición %s; se reintenta", p)
                parar.wait(2)

    def correr(self, parar: threading.Event) -> None:
        hilos = [threading.Thread(target=self.correr_particion, args=(p, parar), name=f"particion-{p}", daemon=True)
                 for p in self.particiones]
        for h in hilos:
            h.start()
        log.info("Worker atendiendo las particiones %s", self.particiones)
        for h in hilos:
            h.join()
        log.info("Worker detenido")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--particiones", help="Lista separada por comas; por defecto todas")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
    cola = get_cola()
    if cola is None:
        raise SystemExit("Falta REDIS_URL: no hay cola que atender")
    if not cola.responde():
        raise SystemExit("No se pudo conectar a Redis")
    particiones = [int(x) for x in args.particiones.split(",")] if args.particiones else None
    parar = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: parar.set())
    Worker(cola, get_agente(), particiones=particiones).correr(parar)


if __name__ == "__main__":
    main()
