"""Búsqueda semántica en la base de conocimiento de un ISP (solo documentos activos de ese ISP)."""

import logging
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from fuyu.conocimiento.modelos import Documento, Fragmento
from fuyu.conocimiento.ingesta import Embeber


@dataclass
class Pasaje:
    documento: str
    version: int
    pagina: int | None
    texto: str
    similitud: float

    def cita(self) -> str:
        return f"{self.documento} v{self.version}" + (f", pág. {self.pagina}" if self.pagina else "")


log = logging.getLogger(__name__)


def _escaneo_iterativo(db: Session) -> None:
    """`SET LOCAL hnsw.iterative_scan = strict_order` en la transacción de la consulta.

    Sin esto el índice HNSW devuelve solo sus `ef_search` (40) vecinos más cercanos de TODOS los ISP y recién después
    se aplica `WHERE tenant_id = ...`: si esos 40 son de otro ISP, el nuestro recibe cero resultados aunque tenga
    documentos relevantes. Con el escaneo iterativo, pgvector sigue buscando hasta reunir los resultados pedidos.
    Es de pgvector >= 0.8; en una versión anterior el parámetro no existe y se sigue sin él (con un aviso). Va en un
    savepoint para que ese fallo no deje la transacción abortada.
    """
    try:
        with db.begin_nested():
            db.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))
    except DBAPIError:
        log.warning("pgvector sin hnsw.iterative_scan (¿versión < 0.8?): la búsqueda puede devolver menos resultados con varios ISP")


def buscar(db: Session, tenant_id: int, consulta: str, embeber: Embeber, k: int = 4, umbral: float = 0.25,
           iterativo: bool = True) -> list[Pasaje]:
    vector = embeber([consulta])[0]
    if iterativo:
        _escaneo_iterativo(db)
    distancia = Fragmento.embedding.cosine_distance(vector)
    filas = db.execute(
        select(Fragmento, Documento, distancia.label("d"))
        .join(Documento, Documento.id == Fragmento.documento_id)
        .where(Fragmento.tenant_id == tenant_id, Documento.tenant_id == tenant_id, Documento.activo.is_(True))
        .order_by(distancia).limit(k)
    ).all()
    return [Pasaje(d.nombre, d.version, f.pagina, f.texto, round(1 - dist, 4)) for f, d, dist in filas
            if 1 - dist >= umbral]
