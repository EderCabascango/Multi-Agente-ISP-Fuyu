"""El resumen para el equipo del ERP no puede contradecir al código: endpoints, eventos y permisos salen de la fuente."""

import re
import typing
from pathlib import Path

from fuyu.erp.contrato import TipoEvento
from fuyu.erp.exportar import contrato
from fuyu.gateway.catalogo import CATALOGO

DOC = (Path(__file__).resolve().parents[2] / "docs" / "CONTRATO_ERP_DANI.md").read_text(encoding="utf-8")


def test_lista_todos_los_endpoints_del_contrato():
    faltan = []
    for ruta, ops in contrato()["paths"].items():
        for metodo in ops:
            normal = re.sub(r"\{(\w+)\}", r"{\1}", ruta)
            if f"`{metodo.upper()} {normal}" not in DOC and f"{metodo.upper()} {normal}" not in DOC:
                faltan.append(f"{metodo.upper()} {ruta}")
    assert not faltan, f"Endpoints del contrato sin documentar en CONTRATO_ERP_DANI.md: {faltan}"


def test_el_numero_de_operaciones_es_el_real():
    total = sum(len(ops) for ops in contrato()["paths"].values())
    assert f"{total} operaciones" in DOC


def test_lista_todos_los_tipos_de_evento():
    assert all(f"`{t}`" in DOC for t in typing.get_args(TipoEvento))


def test_lista_exactamente_los_permisos_que_el_asistente_exige():
    exigidos = {h.permiso for h in CATALOGO.values() if "asistente" in h.agentes and h.permiso}
    seccion = DOC.split("## 4.")[1].split("## 5.")[0]  # los tipos de evento también tienen forma «a.b»: solo la sección de permisos
    documentados = set(re.findall(r"^\| `([a-z_]+\.[a-z_]+)` \|", seccion, re.MULTILINE))
    assert exigidos == documentados, f"exigidos por el código: {exigidos}; documentados: {documentados}"


def test_cada_herramienta_del_asistente_esta_documentada():
    for nombre, h in CATALOGO.items():
        if "asistente" in h.agentes:
            assert f"`{nombre}`" in DOC, nombre
