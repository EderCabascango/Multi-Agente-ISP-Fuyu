"""Tareas periódicas de mantenimiento, fuera del tráfico de mensajes.

    python -m fuyu.tareas --una-vez        # corre todo una vez y termina (para un cron)
    python -m fuyu.tareas --cada 300       # se queda corriendo, cada 5 minutos (un solo proceso)

Hace: seguimiento de prospectos de ventas, borrado de imágenes de comprobantes vencidas, y retención de datos
(mensajes viejos y argumentos de la auditoría de herramientas).
"""

import argparse
import logging
import signal
import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, text, update
from sqlalchemy.orm import Session

from fuyu.agentes.pagos.servicio import purgar_imagenes_vencidas
from fuyu.agentes.ventas.seguimiento import enviar_seguimientos
from fuyu.canales.whatsapp.cliente import FabricaClientes, cliente_de_tenant
from fuyu.canales.whatsapp.modelos import Mensaje
from fuyu.gateway.modelos import LlamadaHerramienta
from fuyu.nucleo.config import Settings, get_settings
from fuyu.nucleo.db import get_sessionmaker

log = logging.getLogger(__name__)


def purgar_mensajes(db: Session, ahora: datetime, dias: int) -> int:
    n = db.execute(delete(Mensaje).where(Mensaje.creado < ahora - timedelta(days=dias))).rowcount
    db.commit()
    return n


def vaciar_argumentos(db: Session, ahora: datetime, dias: int) -> int:
    """La auditoría conserva qué herramienta se usó y con qué resultado; los argumentos (datos personales) se vacían."""
    n = db.execute(update(LlamadaHerramienta).where(LlamadaHerramienta.creado < ahora - timedelta(days=dias),
                                                    LlamadaHerramienta.argumentos != {})
                   .values(argumentos={}, detalle=None)).rowcount
    db.commit()
    return n


def _con_candado(db: Session, nombre: str, tarea):
    """Corre `tarea` solo si ninguna otra instancia está corriendo la MISMA tarea; devuelve None si la saltó.

    El candado es de sesión de Postgres, `pg_try_advisory_lock(hashtext('fuyu_tarea_<nombre>'))`, y vive en una conexión
    propia (las tareas hacen commit y la sesión cambia de conexión). Si el proceso muere, Postgres lo libera solo."""
    clave = {"n": nombre}
    with db.get_bind().connect() as candado:
        if not candado.scalar(text("SELECT pg_try_advisory_lock(hashtext('fuyu_tarea_' || :n))"), clave):
            log.info("La tarea %s ya está corriendo en otra instancia: se omite", nombre)
            return None
        try:
            return tarea()
        finally:
            candado.execute(text("SELECT pg_advisory_unlock(hashtext('fuyu_tarea_' || :n))"), clave)


def ejecutar(db: Session, ahora: datetime, fabrica: FabricaClientes = cliente_de_tenant,
             settings: Settings | None = None) -> dict[str, int | None]:
    """Corre todas las tareas, cada una con su candado. -1 = falló; None = otra instancia la estaba corriendo."""
    s = settings or get_settings()
    tareas = {
        "seguimientos": lambda: enviar_seguimientos(db, ahora, fabrica),
        "imagenes_purgadas": lambda: purgar_imagenes_vencidas(db, ahora),
        "mensajes_borrados": lambda: purgar_mensajes(db, ahora, s.retencion_mensajes_dias),
        "argumentos_vaciados": lambda: vaciar_argumentos(db, ahora, s.retencion_argumentos_dias),
    }
    hecho: dict[str, int | None] = {}
    for nombre, tarea in tareas.items():
        try:  # una tarea que falla no impide las demás
            hecho[nombre] = _con_candado(db, nombre, tarea)
        except Exception:
            db.rollback()
            log.exception("Falló la tarea %s", nombre)
            hecho[nombre] = -1
    return hecho


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--una-vez", action="store_true")
    ap.add_argument("--cada", type=int, default=300, help="segundos entre corridas")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
    parar = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: parar.set())
    while True:
        with get_sessionmaker()() as db:
            log.info("Tareas: %s", ejecutar(db, datetime.now(timezone.utc)))
        if args.una_vez or parar.wait(args.cada):
            break


if __name__ == "__main__":
    main()
