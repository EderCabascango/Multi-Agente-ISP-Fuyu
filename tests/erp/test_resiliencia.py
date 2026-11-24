"""Reintentos, errores de red y configuración del ERP por tenant."""

import json

import httpx
import pytest
from sqlalchemy import select, text

from fuyu.erp.cliente import ClienteErp, ErpNoConfigurado, ErpNoDisponible, erp_de_tenant
from fuyu.erp.contrato import DecisionPago, PagoIn
from fuyu.nucleo.modelos import Tenant
from tests.erp.conftest import D, HOY

PAGO = {"id": 1, "cliente_id": 1, "monto": 35.0, "fecha_pago": "2026-11-11", "banco": "B", "nro_transaccion": "TX1",
        "estado": "pendiente_validacion", "creado": "2026-11-11T15:00:00Z"}


def cliente(manejador, **kw) -> tuple[ClienteErp, list[httpx.Request]]:
    vistos: list[httpx.Request] = []

    def envoltorio(req: httpx.Request) -> httpx.Response:
        vistos.append(req)
        return manejador(req, len(vistos))

    http = httpx.Client(transport=httpx.MockTransport(envoltorio))
    return ClienteErp("http://erp.test/api/", "clave", http=http, espera_base=0, **kw), vistos


def test_get_se_reintenta_ante_5xx_y_funciona():
    erp, vistos = cliente(lambda r, n: httpx.Response(503) if n == 1 else httpx.Response(200, json=[]))
    assert erp.planes() == []
    assert len(vistos) == 2 and str(vistos[0].url) == "http://erp.test/api/planes"  # base con '/' final tolerada
    assert vistos[0].headers["X-API-Key"] == "clave"


def test_get_agota_reintentos_y_falla_con_erp_no_disponible():
    erp, vistos = cliente(lambda r, n: httpx.Response(502, text="bad gateway"))
    with pytest.raises(ErpNoDisponible):
        erp.planes()
    assert len(vistos) == 3  # 1 + 2 reintentos


def test_error_de_red_se_reintenta_y_luego_falla():
    def cae(req, n):
        raise httpx.ConnectError("sin ruta")

    erp, vistos = cliente(cae)
    with pytest.raises(ErpNoDisponible, match="error de red"):
        erp.planes()
    assert len(vistos) == 3


def test_errores_4xx_no_se_reintentan():
    erp, vistos = cliente(lambda r, n: httpx.Response(404, json={"detail": "no existe"}))
    with pytest.raises(Exception, match="no existe"):
        erp.estado_cuenta(1)
    assert len(vistos) == 1


def test_post_reintenta_con_la_misma_clave_de_idempotencia():
    erp, vistos = cliente(lambda r, n: httpx.Response(503) if n == 1 else httpx.Response(201, json=PAGO))
    erp.registrar_pago(PagoIn(cliente_id=1, monto=D("35"), fecha_pago=HOY, banco="Banco X", nro_transaccion="TX1"))
    assert len(vistos) == 2
    assert vistos[0].headers["Idempotency-Key"] == vistos[1].headers["Idempotency-Key"]
    assert json.loads(vistos[0].content)["monto"] == 35.0


def test_cada_post_nuevo_usa_su_propia_clave():
    erp, vistos = cliente(lambda r, n: httpx.Response(201, json=PAGO))
    datos = PagoIn(cliente_id=1, monto=D("35"), fecha_pago=HOY, banco="Banco X", nro_transaccion="TX1")
    erp.registrar_pago(datos)
    erp.registrar_pago(datos)
    assert vistos[0].headers["Idempotency-Key"] != vistos[1].headers["Idempotency-Key"]


def test_decidir_pago_no_se_reintenta():
    erp, vistos = cliente(lambda r, n: httpx.Response(503))
    with pytest.raises(ErpNoDisponible):
        erp.decidir_pago(1, DecisionPago(accion="aprobar", usuario="lucia"))
    assert len(vistos) == 1


# ---------- Configuración por tenant ----------

def test_tenant_sin_erp_no_tiene_cliente(db):
    fuyu = db.scalar(select(Tenant).where(Tenant.slug == "fuyu"))
    assert not fuyu.erp_configurado
    with pytest.raises(ErpNoConfigurado, match="fuyu"):
        erp_de_tenant(fuyu)


def test_erp_del_tenant_se_guarda_cifrado(client_superadmin, db):
    t = client_superadmin.post("/admin/tenants", json={"slug": "isp-erp", "nombre": "ISP ERP"}).json()
    assert t["erp_configurado"] is False
    r = client_superadmin.patch(f"/admin/tenants/{t['id']}", json={
        "erp_url": "http://127.0.0.1:8000/erp-mock", "erp_clave": "erp-mock-clave"})
    assert r.status_code == 200 and r.json()["erp_configurado"] is True and r.json()["erp_url"].endswith("/erp-mock")
    assert "erp-mock-clave" not in r.text

    crudo = db.execute(text("SELECT erp_clave_cifrada FROM tenants WHERE id = :i"), {"i": t["id"]}).scalar_one()
    assert "erp-mock-clave" not in crudo
    tenant = db.get(Tenant, t["id"])
    cliente_erp = erp_de_tenant(tenant)
    assert cliente_erp._clave == "erp-mock-clave" and cliente_erp._url.endswith("/erp-mock")


def test_url_del_erp_invalida(client_superadmin):
    t = client_superadmin.post("/admin/tenants", json={"slug": "isp-erp", "nombre": "ISP ERP"}).json()
    assert client_superadmin.patch(f"/admin/tenants/{t['id']}", json={"erp_url": "ftp://x"}).status_code == 422
