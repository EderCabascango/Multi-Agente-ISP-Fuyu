"""Aislamiento entre ISPs de punta a punta: búsqueda vectorial, asistente interno (A1) y bandeja de conversaciones.

Los dos ISP comparten a propósito lo que más fácil se cruza: los mismos ids de usuario del ERP, el mismo nombre de
sesión, el mismo teléfono de cliente y documentos que hablan de lo mismo.
"""

import pytest
from sqlalchemy import select

from fuyu.agentes.asistente.modelos import AsistenteTurno
from fuyu.agentes.asistente.rutas import get_llm
from fuyu.conocimiento.rutas import get_embeber
from fuyu.erp.cliente import get_fabrica_erp
from fuyu.main import app
from fuyu.nucleo.modelos import Contacto, Tenant
from tests.conftest import tenant_id
from tests.orquestador.conftest import erp_mock  # noqa: F401  (fixture)
from tests.orquestador.fake import ModeloFalso, dice, embedding_falso, llama

COBRADOR = {"Authorization": "Bearer token-cobrador"}  # usuario id 2 en el ERP de los dos ISP
TEL = "593982892471"


@pytest.fixture
def isp_b(client_superadmin, db):
    t = client_superadmin.post("/admin/tenants", json={"slug": "isp-b", "nombre": "ISP B", "agentes": ["ventas", "asistente"]}).json()
    clave = client_superadmin.post(f"/admin/tenants/{t['id']}/claves", json={"nombre": "ERP"}).json()["clave"]
    db.get(Tenant, tenant_id()).agentes = ["ventas", "asistente"]
    db.commit()
    return {"id": t["id"], "h": {"X-API-Key": clave}}


@pytest.fixture
def servicios(erp_mock):  # noqa: F811
    llms: list[ModeloFalso] = []

    def instalar(llm: ModeloFalso):
        llms.append(llm)
        app.dependency_overrides[get_llm] = lambda: llm
        app.dependency_overrides[get_fabrica_erp] = lambda: (lambda _t: erp_mock)
        app.dependency_overrides[get_embeber] = lambda: (lambda textos: [embedding_falso(x) for x in textos])
        return llm

    yield instalar
    for dep in (get_llm, get_fabrica_erp, get_embeber):
        app.dependency_overrides.pop(dep, None)


def subir(client, texto, headers=None):
    r = client.post("/documentos", files={"archivo": ("politica.md", texto.encode())}, headers=headers or {})
    assert r.status_code == 201, r.text


# ---------- Búsqueda vectorial ----------

def test_la_busqueda_vectorial_no_cruza_isps_aunque_los_documentos_se_llamen_igual(client, isp_b, servicios):
    servicios(ModeloFalso())  # instala también los embeddings falsos
    subir(client, "Politica de cortes de Fuyu: el corte por mora es a los cinco dias.")
    subir(client, "Politica de cortes del ISP B: el corte por mora es a los quince dias.", isp_b["h"])
    de_a = client.get("/documentos/buscar", params={"q": "corte por mora dias"}).json()
    de_b = client.get("/documentos/buscar", params={"q": "corte por mora dias"}, headers=isp_b["h"]).json()
    assert de_a and all("Fuyu" in p["texto"] for p in de_a) and not any("ISP B" in p["texto"] for p in de_a)
    assert de_b and all("ISP B" in p["texto"] for p in de_b) and not any("Fuyu" in p["texto"] for p in de_b)
    assert [d["version"] for d in client.get("/documentos", headers=isp_b["h"]).json()] == [1]  # cada ISP con su versión 1


# ---------- Asistente interno (A1) ----------

def preguntar(client, texto, headers, **extra):
    return client.post("/asistente/chat", json={"mensaje": texto, **extra}, headers={**COBRADOR, **headers})


def test_el_asistente_no_cruza_documentos_memoria_ni_valoraciones_entre_isps(client, isp_b, servicios, db):
    llm = servicios(ModeloFalso(grande=[
        llama("buscar_conocimiento", {"consulta": "promocion exclusiva"}), dice("Respuesta de A."),
        llama("buscar_conocimiento", {"consulta": "promocion exclusiva"}), dice("Respuesta de B."),
        dice("Segunda de B.")]))
    subir(client, "Promocion exclusiva de Fuyu: instalacion gratis en diciembre.")
    subir(client, "Promocion exclusiva del ISP B: dos meses gratis.", isp_b["h"])

    a = preguntar(client, "¿qué promoción hay?", {}, sesion="principal").json()
    b = preguntar(client, "¿qué promoción hay?", isp_b["h"], sesion="principal").json()  # mismo usuario (id 2) y misma sesión

    herramienta_a = llm.de("grande")[1]["mensajes"][-1]["content"]
    herramienta_b = llm.de("grande")[3]["mensajes"][-1]["content"]
    assert "instalacion gratis" in herramienta_a and "dos meses gratis" not in herramienta_a
    assert "dos meses gratis" in herramienta_b and "instalacion gratis" not in herramienta_b
    assert [f["cita"] for f in a["fuentes"]] == ["politica.md v1"] and [f["cita"] for f in b["fuentes"]] == ["politica.md v1"]

    # La memoria de B no arrastra la conversación de A, aunque el usuario y la sesión sean los mismos.
    preguntar(client, "otra pregunta", isp_b["h"], sesion="principal")
    historial_b = [m["content"] for m in llm.de("grande")[4]["mensajes"][1:]]
    assert historial_b == ["¿qué promoción hay?", "Respuesta de B.", "otra pregunta"]

    # B no puede valorar el turno de A.
    assert client.post(f"/asistente/respuestas/{a['id']}/valoracion", json={"valoracion": 1},
                       headers={**COBRADOR, **isp_b["h"]}).status_code == 404
    por_isp = {t.tenant_id: t.pregunta for t in db.scalars(select(AsistenteTurno).where(AsistenteTurno.id == a["id"]))}
    assert por_isp == {tenant_id(): "¿qué promoción hay?"}


def test_un_isp_sin_el_modulo_asistente_no_puede_usarlo_con_el_jwt_de_otro(client, isp_b, servicios, db):
    servicios(ModeloFalso(grande=[dice("hola")]))
    db.get(Tenant, isp_b["id"]).agentes = ["ventas"]
    db.commit()
    assert preguntar(client, "hola", isp_b["h"]).status_code == 403
    assert preguntar(client, "hola", {}).status_code == 200  # el ISP A, que sí lo contrató, sigue funcionando


# ---------- Bandeja de conversaciones ----------

def test_la_bandeja_de_humano_no_se_cruza_aunque_el_telefono_sea_el_mismo(client, isp_b, db):
    ca = Contacto(tenant_id=tenant_id(), telefono=TEL, modo="humano", traspaso_motivo="Cliente molesto de A")
    cb = Contacto(tenant_id=isp_b["id"], telefono=TEL, modo="humano", traspaso_motivo="Reclamo de B")
    db.add_all([ca, cb])
    db.commit()
    assert [x["motivo"] for x in client.get("/conversaciones/humano").json()] == ["Cliente molesto de A"]
    assert [x["motivo"] for x in client.get("/conversaciones/humano", headers=isp_b["h"]).json()] == ["Reclamo de B"]

    # B no puede liberar ni tomar la conversación de A (ni A la de B)
    assert client.post(f"/conversaciones/{ca.id}/liberar", headers=isp_b["h"]).status_code == 404
    assert client.post(f"/conversaciones/{ca.id}/tomar", headers=isp_b["h"]).status_code == 404
    assert client.post(f"/conversaciones/{cb.id}/liberar").status_code == 404
    db.expire_all()
    assert db.get(Contacto, ca.id).modo == "humano"

    # Liberar la propia no afecta a la del otro ISP
    assert client.post(f"/conversaciones/{ca.id}/liberar").json()["modo"] == "bot"
    assert [x["motivo"] for x in client.get("/conversaciones/humano", headers=isp_b["h"]).json()] == ["Reclamo de B"]
