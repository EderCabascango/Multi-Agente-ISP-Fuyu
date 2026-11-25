"""Búsqueda semántica en la base de conocimiento de un ISP (solo documentos activos de ese ISP)."""

from dataclasses import dataclass

from sqlalchemy import select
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


def buscar(db: Session, tenant_id: int, consulta: str, embeber: Embeber, k: int = 4, umbral: float = 0.25) -> list[Pasaje]:
    vector = embeber([consulta])[0]
    distancia = Fragmento.embedding.cosine_distance(vector)
    filas = db.execute(
        select(Fragmento, Documento, distancia.label("d"))
        .join(Documento, Documento.id == Fragmento.documento_id)
        .where(Fragmento.tenant_id == tenant_id, Documento.tenant_id == tenant_id, Documento.activo.is_(True))
        .order_by(distancia).limit(k)
    ).all()
    return [Pasaje(d.nombre, d.version, f.pagina, f.texto, round(1 - dist, 4)) for f, d, dist in filas
            if 1 - dist >= umbral]
