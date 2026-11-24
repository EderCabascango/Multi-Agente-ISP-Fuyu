from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from fuyu.erp.cliente import ClienteErp
from fuyu.erp.mock.app import CLAVE_MOCK, crear_app_mock
from fuyu.gateway import Contexto, ToolGateway
from fuyu.nucleo.modelos import Contacto, Tenant
from tests.conftest import tenant_id

MARIA = "593982892471"  # cliente 1 del ERP simulado
CARLOS = "593993333333"  # cliente 4


@pytest.fixture
def erp_mock():
    app = crear_app_mock(hoy=lambda: date(2026, 11, 11))
    http = TestClient(app, base_url="http://erp.test")
    return ClienteErp("http://erp.test", CLAVE_MOCK, http=http, espera_base=0)


@pytest.fixture
def tenant(db):
    t = db.get(Tenant, tenant_id())
    t.agentes = ["ventas", "pagos", "soporte"]
    db.commit()
    return t


@pytest.fixture
def contacto(db, tenant):
    def crear(telefono: str = MARIA, tenant_: Tenant | None = None) -> Contacto:
        tid = (tenant_ or tenant).id
        c = db.scalars(select(Contacto).where(Contacto.tenant_id == tid, Contacto.telefono == telefono)).first()
        if c is None:
            c = Contacto(tenant_id=tid, telefono=telefono)
            db.add(c)
            db.commit()
        return c

    return crear


@pytest.fixture
def gateway(db, tenant, contacto, erp_mock):
    """Fábrica: gateway(agente, telefono=MARIA, conversacion='conv-1') con el ERP simulado."""

    def crear(agente: str, telefono: str | None = MARIA, conversacion: str = "conv-1", erp=None, t=None) -> ToolGateway:
        t = t or tenant
        c = contacto(telefono, t) if telefono else None
        return ToolGateway(db, Contexto(tenant=t, agente=agente, conversacion=conversacion, contacto=c),
                           fabrica_erp=lambda _t: erp or erp_mock)

    return crear


def erp_caido() -> ClienteErp:
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    return ClienteErp("http://erp.test", "x", http=http, reintentos=1, espera_base=0)
