from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from fuyu.erp.cliente import ClienteErp
from fuyu.erp.mock.app import CLAVE_MOCK, crear_app_mock

HOY = date(2026, 11, 11)
D = Decimal


@pytest.fixture
def app_erp():
    return crear_app_mock(hoy=lambda: HOY)


@pytest.fixture
def erp(app_erp):
    """Cliente real del ERP hablando con el ERP simulado (sin red)."""
    http = TestClient(app_erp, base_url="http://erp.test")
    return ClienteErp("http://erp.test", CLAVE_MOCK, http=http, espera_base=0)


@pytest.fixture
def eventos(app_erp):
    """Lo que el ERP simulado habría enviado por webhook."""
    http = TestClient(app_erp, headers={"X-API-Key": CLAVE_MOCK})
    return lambda: http.get("/_mock/eventos").json()
