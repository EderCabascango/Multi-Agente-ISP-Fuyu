"""Aislamiento entre ISPs: lo de un tenant nunca se ve, se toca ni se mezcla con lo de otro."""


import pytest
from sqlalchemy import inspect, select

from fuyu.nucleo.db import Base, get_engine
from fuyu.nucleo.modelos import Contacto
from tests.canales.whatsapp.test_webhook import enviar, payload, texto
from tests.conftest import nuevo_lead, tenant_id

FRANJA = {"dia_semana": 4, "hora_inicio": "09:00", "hora_fin": "12:00"}
VIERNES = "2026-11-13T10:00:00"


@pytest.fixture
def isp_b(client_superadmin):
    """Un segundo ISP con el módulo de ventas, su clave y su número de WhatsApp."""
    t = client_superadmin.post("/admin/tenants", json={"slug": "isp-b", "nombre": "ISP B", "agentes": ["ventas"]}).json()
    client_superadmin.patch(f"/admin/tenants/{t['id']}", json={"whatsapp_phone_number_id": "222333444"})
    clave = client_superadmin.post(f"/admin/tenants/{t['id']}/claves", json={"nombre": "ERP"}).json()["clave"]
    return {"id": t["id"], "headers": {"X-API-Key": clave}, "ics_token": t["ics_token"]}


def test_toda_tabla_de_datos_lleva_tenant_id():
    """Si alguien agrega una tabla sin tenant_id, este test obliga a decidir por qué."""
    sin_tenant = {"tenants", "claves_api"}  # globales de la plataforma
    columnas = {t: {c["name"] for c in inspect(get_engine()).get_columns(t)} for t in Base.metadata.tables}
    faltan = [t for t, cols in columnas.items() if t not in sin_tenant and "tenant_id" not in cols]
    assert not faltan, f"Tablas sin tenant_id: {faltan}"


def test_leads_aislados(client, isp_b, db):
    a = client.post("/leads", json={"telefono": "0982892471", "nombre": "De Fuyu"}).json()
    b = client.post("/leads", headers=isp_b["headers"], json={"telefono": "0982892471", "nombre": "De B"}).json()
    assert a["id"] != b["id"]  # el mismo teléfono es un lead distinto en cada ISP

    assert [l["nombre"] for l in client.get("/leads").json()] == ["De Fuyu"]
    assert [l["nombre"] for l in client.get("/leads", headers=isp_b["headers"]).json()] == ["De B"]
    assert client.get(f"/leads/{b['id']}").status_code == 404
    assert client.get(f"/leads/{a['id']}", headers=isp_b["headers"]).status_code == 404
    assert client.get("/leads", params={"telefono": "0982892471"}, headers=isp_b["headers"]).json()[0]["nombre"] == "De B"


def test_horarios_y_bloqueos_aislados(client, isp_b):
    h = client.post("/horarios-base", json=FRANJA).json()
    b = client.post("/bloqueos", json={"inicio": "2026-11-20T08:00:00", "fin": "2026-11-20T13:00:00"}).json()

    assert client.get("/horarios-base", headers=isp_b["headers"]).json() == []
    assert client.get("/bloqueos", headers=isp_b["headers"]).json() == []
    # Tocar un registro ajeno es como si no existiera
    assert client.patch(f"/horarios-base/{h['id']}", headers=isp_b["headers"], json={"hora_fin": "11:00"}).status_code == 404
    assert client.delete(f"/horarios-base/{h['id']}", headers=isp_b["headers"]).status_code == 404
    assert client.patch(f"/bloqueos/{b['id']}", headers=isp_b["headers"], json={"motivo": "x"}).status_code == 404
    assert client.delete(f"/bloqueos/{b['id']}", headers=isp_b["headers"]).status_code == 404
    assert len(client.get("/horarios-base").json()) == 1 and len(client.get("/bloqueos").json()) == 1


def test_disponibilidad_usa_solo_el_horario_propio(client, isp_b):
    client.post("/horarios-base", json=FRANJA)
    params = {"desde": "2026-11-13", "hasta": "2026-11-13"}
    assert len(client.get("/disponibilidad", params=params).json()) == 6
    assert client.get("/disponibilidad", params=params, headers=isp_b["headers"]).json() == []


def test_citas_aisladas(client, isp_b):
    client.post("/horarios-base", json=FRANJA)
    lead_a = client.post("/leads", json={"telefono": "0982892471", "nombre": "A"}).json()
    cita = client.post("/citas", json={"lead_id": lead_a["id"], "inicio": VIERNES})
    assert cita.status_code == 201, cita.text
    cid = cita.json()["id"]

    assert client.get("/citas", headers=isp_b["headers"]).json() == []
    assert client.get(f"/citas/{cid}", headers=isp_b["headers"]).status_code == 404
    assert client.patch(f"/citas/{cid}", headers=isp_b["headers"], json={"estado": "cancelada"}).status_code == 404
    assert client.get(f"/citas/{cid}").json()["estado"] == "pendiente"
    # Tampoco se puede agendar con el lead de otro ISP
    r = client.post("/citas", headers=isp_b["headers"], json={"lead_id": lead_a["id"], "inicio": VIERNES, "forzar": True})
    assert r.status_code == 404


def test_dos_isps_pueden_tener_citas_a_la_misma_hora(client, isp_b):
    for h in ({}, isp_b["headers"]):
        client.post("/horarios-base", headers=h, json=FRANJA)
    la = client.post("/leads", json={"telefono": "0982892471"}).json()
    lb = client.post("/leads", headers=isp_b["headers"], json={"telefono": "0982892471"}).json()
    assert client.post("/citas", json={"lead_id": la["id"], "inicio": VIERNES}).status_code == 201
    r = client.post("/citas", headers=isp_b["headers"], json={"lead_id": lb["id"], "inicio": VIERNES})
    assert r.status_code == 201, r.text  # el anti-solape es por tenant
    # ...pero dentro de un mismo ISP sigue chocando
    otro = client.post("/leads", json={"telefono": "0991112233"}).json()
    assert client.post("/citas", json={"lead_id": otro["id"], "inicio": VIERNES}).status_code == 409


def test_feed_ics_solo_con_las_citas_del_dueno_del_token(client, isp_b, db):
    client.post("/horarios-base", json=FRANJA)
    client.post("/horarios-base", headers=isp_b["headers"], json=FRANJA)
    la = client.post("/leads", json={"telefono": "0982892471", "nombre": "Cliente de Fuyu"}).json()
    lb = client.post("/leads", headers=isp_b["headers"], json={"telefono": "0991112233", "nombre": "Cliente de B"}).json()
    client.post("/citas", json={"lead_id": la["id"], "inicio": VIERNES})
    client.post("/citas", headers=isp_b["headers"], json={"lead_id": lb["id"], "inicio": "2026-11-13T11:00:00"})

    feed_b = client.get("/calendario.ics", params={"token": isp_b["ics_token"]}).text
    assert "Cliente de B" in feed_b and "Cliente de Fuyu" not in feed_b
    assert "X-WR-CALNAME:ISP B · Citas" in feed_b


def test_webhook_atribuye_cada_mensaje_al_isp_dueno_del_numero(client, isp_b, cliente_wa, db):
    enviar(client, payload(texto("Hola Fuyu", id="w-a"), phone_number_id="123456789"))
    enviar(client, payload(texto("Hola B", id="w-b"), phone_number_id="222333444"))
    contactos = db.scalars(select(Contacto).order_by(Contacto.id)).all()
    assert [(c.tenant_id, c.telefono) for c in contactos] == [
        (tenant_id(), "593982892471"), (isp_b["id"], "593982892471")]  # mismo teléfono, dos contactos


def test_simulador_opera_en_el_tenant_de_la_clave(client, isp_b, db):
    client.post("/simular", headers=isp_b["headers"], json={"telefono": "0982892471", "texto": "Hola"})
    assert [c.tenant_id for c in db.scalars(select(Contacto)).all()] == [isp_b["id"]]


def test_nuevo_lead_helper_respeta_el_tenant(db, isp_b):
    nuevo_lead(db, "593991230000", "Ajeno", tenant=isp_b["id"])
    assert db.scalars(select(Contacto).where(Contacto.tenant_id == tenant_id())).all() == []
