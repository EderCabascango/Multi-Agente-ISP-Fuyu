"""pgvector con varios ISP: el filtro por tenant no debe dejar resultados vacíos por post-filtrado del índice HNSW."""

import math
import random

from sqlalchemy import text

from fuyu.conocimiento.busqueda import buscar
from fuyu.conocimiento.modelos import DIMENSIONES, Documento, Fragmento
from fuyu.nucleo.modelos import Tenant
from tests.conftest import tenant_id

AZAR = random.Random(7)


def _unitario(v):
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v]


CONSULTA_VEC = _unitario([AZAR.gauss(0, 1) for _ in range(DIMENSIONES)])


def _cerca(cuanto: float):
    """Un vector unitario a una distancia controlada de la consulta (cuanto=0.1 -> muy parecido; 1.0 -> otro tema)."""
    ruido = _unitario([AZAR.gauss(0, 1) for _ in range(DIMENSIONES)])
    return _unitario([c + cuanto * r for c, r in zip(CONSULTA_VEC, ruido)])


def _doc(db, tid, nombre, vectores):
    d = Documento(tenant_id=tid, nombre=nombre, version=1, tipo="md", hash_contenido=nombre, fragmentos=len(vectores))
    db.add(d)
    db.flush()
    db.add_all(Fragmento(tenant_id=tid, documento_id=d.id, orden=i, texto=f"{nombre} #{i}", embedding=v)
               for i, v in enumerate(vectores))
    return d


def _dos_isps(db):
    """El ISP A (fuyu) tiene 150 fragmentos casi idénticos a la pregunta; el ISP B solo 3, más lejanos pero relevantes."""
    b = Tenant(slug="isp-vec", nombre="ISP Vec", agentes=["ventas"], ics_token="tok-vec")
    db.add(b)
    db.flush()
    _doc(db, tenant_id(), "a.md", [_cerca(0.05) for _ in range(150)])
    _doc(db, b.id, "b.md", [_cerca(1.0) for _ in range(3)])
    db.commit()
    return b


def _buscar_con_hnsw(db, tid, **kw):
    """Con tablas chicas Postgres prefiere un orden exacto y el problema no aparece. Dentro de esta transacción (que se
    deshace con rollback) se quitan los índices btree y se prohíben el escaneo secuencial y el sort para obligar al HNSW."""
    db.execute(text("DROP INDEX ix_fragmentos_tenant_id"))
    db.execute(text("DROP INDEX ix_fragmentos_documento"))
    db.execute(text("SET LOCAL enable_seqscan = off"))
    db.execute(text("SET LOCAL enable_sort = off"))
    try:
        return buscar(db, tid, "pregunta", lambda _t: [CONSULTA_VEC], umbral=0.0, **kw)
    finally:
        db.rollback()


def test_el_isp_chico_encuentra_lo_suyo_aunque_el_grande_tenga_todos_los_vecinos_cercanos(db):
    b = _dos_isps(db)
    bid = b.id
    con = _buscar_con_hnsw(db, bid, k=3)
    sin = _buscar_con_hnsw(db, bid, k=3, iterativo=False)
    assert {p.documento for p in con} == {"b.md"} and len(con) == 3
    assert sin == [], "si esto deja de ser vacío, la prueba ya no demuestra el problema del post-filtrado"


def test_el_escaneo_iterativo_queda_activo_en_la_transaccion_de_la_consulta(db):
    buscar(db, tenant_id(), "pregunta", lambda _t: [CONSULTA_VEC])
    assert db.scalar(text("SHOW hnsw.iterative_scan")) == "strict_order"
    db.rollback()
    assert db.scalar(text("SHOW hnsw.iterative_scan")) == "off"  # LOCAL: no se filtra a otras consultas del mismo proceso


def test_nunca_se_devuelve_un_pasaje_de_otro_isp_ni_en_el_peor_caso(db):
    b = _dos_isps(db)
    bid = b.id
    de_a = _buscar_con_hnsw(db, tenant_id(), k=10)
    de_b = _buscar_con_hnsw(db, bid, k=10)
    assert len(de_a) == 10 and {p.documento for p in de_a} == {"a.md"}
    assert len(de_b) == 3 and {p.documento for p in de_b} == {"b.md"}
