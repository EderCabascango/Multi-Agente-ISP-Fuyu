import pytest
from fastapi.testclient import TestClient

from fuyu.agentes.base import get_agente
from fuyu.canales.whatsapp.cliente import ClienteSimulado
from fuyu.erp.mock.app import CLAVE_MOCK, crear_app_mock
from fuyu.erp.cliente import ClienteErp
from fuyu.main import app
from fuyu.nucleo.config import get_settings
from fuyu.orquestador import Orquestador
from tests.conftest import tenant_id
from tests.orquestador.fake import ModeloFalso
from datetime import date
from fuyu.nucleo.modelos import Tenant

MARIA = "593982892471"


@pytest.fixture
def erp_mock():
    http = TestClient(crear_app_mock(hoy=lambda: date(2026, 11, 11)), base_url="http://erp.test")
    return ClienteErp("http://erp.test", CLAVE_MOCK, http=http, espera_base=0)


@pytest.fixture
def isp_completo(db):
    """El tenant de pruebas con los tres módulos de WhatsApp contratados."""
    t = db.get(Tenant, tenant_id())
    t.agentes = ["ventas", "pagos", "soporte"]
    db.commit()
    return t


@pytest.fixture
def bot(client, isp_completo, erp_mock):
    """Instala un orquestador con modelo falso como agente de la app. Uso: llm = bot(pequeno=[...], grande=[...])."""

    def instalar(pequeno=None, grande=None) -> ModeloFalso:
        llm = ModeloFalso(pequeno, grande)
        orq = Orquestador(llm, fabrica_erp=lambda _t: erp_mock, settings=get_settings())
        app.dependency_overrides[get_agente] = lambda: orq
        return llm

    yield instalar
    app.dependency_overrides.pop(get_agente, None)


def simular(client, texto: str, telefono: str = MARIA) -> list[str]:
    r = client.post("/simular", json={"telefono": telefono, "texto": texto})
    assert r.status_code == 200, r.text
    return [x["legible"] for x in r.json()["respuestas"]]
