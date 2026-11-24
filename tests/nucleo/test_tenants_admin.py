"""Administración de la plataforma: ISPs (tenants), módulos contratados, WhatsApp y claves de API."""

from sqlalchemy import select, text

from fuyu.nucleo.modelos import ClaveApi, Tenant
from fuyu.nucleo.seguridad import hash_clave
from tests.conftest import CLAVE_FUYU, CLAVE_SUPERADMIN

NUEVO = {"slug": "isp-andes", "nombre": "ISP Andes", "agentes": ["ventas"]}


def test_solo_el_superadmin_entra_a_admin(client, client_superadmin):
    assert client_superadmin.get("/admin/tenants").status_code == 200
    assert client.get("/admin/tenants").status_code == 401  # la clave de un ISP no administra la plataforma
    assert client.get("/admin/tenants", headers={"X-API-Key": ""}).status_code == 401


def test_la_clave_de_superadmin_no_opera_datos_de_un_isp(client_superadmin):
    for ruta in ("/citas", "/leads", "/horarios-base"):
        assert client_superadmin.get(ruta).status_code == 401, ruta


def test_crear_tenant(client_superadmin):
    r = client_superadmin.post("/admin/tenants", json=NUEVO)
    assert r.status_code == 201, r.text
    t = r.json()
    assert (t["slug"], t["agentes"], t["activo"], t["whatsapp_configurado"]) == ("isp-andes", ["ventas"], True, False)
    assert len(t["ics_token"]) >= 32
    assert client_superadmin.post("/admin/tenants", json=NUEVO).status_code == 409


def test_validaciones_del_tenant(client_superadmin):
    assert client_superadmin.post("/admin/tenants", json={**NUEVO, "slug": "Con Espacios"}).status_code == 422
    r = client_superadmin.post("/admin/tenants", json={**NUEVO, "agentes": ["ventas", "magia"]})
    assert r.status_code == 422 and "magia" in r.text


def test_clave_se_muestra_una_vez_y_solo_se_guarda_el_hash(client_superadmin, db):
    t = client_superadmin.post("/admin/tenants", json=NUEVO).json()
    r = client_superadmin.post(f"/admin/tenants/{t['id']}/claves", json={"nombre": "ERP"})
    assert r.status_code == 201
    clave = r.json()["clave"]
    assert clave.startswith("fk_") and r.json()["prefijo"] == clave[:10]

    guardada = db.scalar(select(ClaveApi).where(ClaveApi.tenant_id == t["id"]))
    assert guardada.hash == hash_clave(clave) and clave not in (guardada.hash, guardada.prefijo)
    listado = client_superadmin.get(f"/admin/tenants/{t['id']}/claves").json()
    assert "clave" not in listado[0] and listado[0]["prefijo"] == clave[:10]

    # La clave funciona y pertenece a su tenant
    r = client_superadmin.post("/horarios-base", headers={"X-API-Key": clave},
                               json={"dia_semana": 0, "hora_inicio": "09:00", "hora_fin": "12:00"})
    assert r.status_code == 201


def test_clave_revocada_deja_de_funcionar(client_superadmin):
    t = client_superadmin.post("/admin/tenants", json=NUEVO).json()
    c = client_superadmin.post(f"/admin/tenants/{t['id']}/claves", json={"nombre": "ERP"}).json()
    h = {"X-API-Key": c["clave"]}
    assert client_superadmin.get("/leads", headers=h).status_code == 200
    assert client_superadmin.delete(f"/admin/tenants/{t['id']}/claves/{c['id']}").status_code == 204
    assert client_superadmin.get("/leads", headers=h).status_code == 401
    assert client_superadmin.delete(f"/admin/tenants/{t['id']}/claves/9999").status_code == 404


def test_tenant_inactivo_pierde_el_acceso(client, client_superadmin, db):
    fuyu = db.scalar(select(Tenant).where(Tenant.slug == "fuyu"))
    assert client.get("/leads").status_code == 200
    client_superadmin.patch(f"/admin/tenants/{fuyu.id}", json={"activo": False})
    assert client.get("/leads").status_code == 401
    assert client.get("/calendario.ics", params={"token": fuyu.ics_token}).status_code == 401


def test_modulo_no_contratado_da_403(client_superadmin):
    t = client_superadmin.post("/admin/tenants", json={**NUEVO, "agentes": []}).json()
    c = client_superadmin.post(f"/admin/tenants/{t['id']}/claves", json={"nombre": "ERP"}).json()
    r = client_superadmin.get("/leads", headers={"X-API-Key": c["clave"]})
    assert r.status_code == 403 and "ventas" in r.json()["detail"]
    client_superadmin.patch(f"/admin/tenants/{t['id']}", json={"agentes": ["ventas"]})
    assert client_superadmin.get("/leads", headers={"X-API-Key": c["clave"]}).status_code == 200


def test_token_de_whatsapp_se_guarda_cifrado_y_no_se_devuelve(client_superadmin, db):
    t = client_superadmin.post("/admin/tenants", json=NUEVO).json()
    r = client_superadmin.patch(f"/admin/tenants/{t['id']}", json={
        "whatsapp_phone_number_id": "555000111", "whatsapp_token": "EAAG-token-secreto-de-meta"})
    assert r.status_code == 200
    assert r.json()["whatsapp_configurado"] is True
    assert "EAAG" not in r.text and "token" not in r.json()

    crudo = db.execute(text("SELECT whatsapp_token_cifrado FROM tenants WHERE id = :i"), {"i": t["id"]}).scalar_one()
    assert crudo and "EAAG-token-secreto-de-meta" not in crudo
    from fuyu.nucleo.secretos import descifrar
    assert descifrar(crudo) == "EAAG-token-secreto-de-meta"


def test_numero_de_whatsapp_no_se_comparte_entre_tenants(client_superadmin):
    a = client_superadmin.post("/admin/tenants", json=NUEVO).json()
    b = client_superadmin.post("/admin/tenants", json={**NUEVO, "slug": "isp-costa"}).json()
    ok = client_superadmin.patch(f"/admin/tenants/{a['id']}", json={"whatsapp_phone_number_id": "777888999"})
    assert ok.status_code == 200
    assert client_superadmin.patch(f"/admin/tenants/{b['id']}",
                                   json={"whatsapp_phone_number_id": "777888999"}).status_code == 409


def test_rotar_ics_invalida_el_link_anterior(client, client_superadmin, db):
    fuyu = db.scalar(select(Tenant).where(Tenant.slug == "fuyu"))
    viejo = fuyu.ics_token
    assert client.get("/calendario.ics", params={"token": viejo}).status_code == 200
    nuevo = client_superadmin.post(f"/admin/tenants/{fuyu.id}/rotar-ics").json()["ics_token"]
    assert nuevo != viejo
    assert client.get("/calendario.ics", params={"token": viejo}).status_code == 401
    assert client.get("/calendario.ics", params={"token": nuevo}).status_code == 200
