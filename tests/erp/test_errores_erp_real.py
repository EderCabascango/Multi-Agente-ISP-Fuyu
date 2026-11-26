"""El ERP real (Django REST) responde errores con otro formato que el contrato: se entienden ambos."""

import httpx
import pytest

from fuyu.erp.cliente import ClienteErp, ErpConflicto, ErpDatosInvalidos, ErpNoEncontrado


def _cliente(status: int, cuerpo: dict) -> ClienteErp:
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status, json=cuerpo)))
    return ClienteErp("http://erp", "clave", http=http, reintentos=0, espera_base=0)


def test_error_con_formato_del_erp_real_se_lee_el_mensaje():
    erp = _cliente(404, {"error": {"code": "not_found", "message": "Cliente no existe", "details": {}}})
    with pytest.raises(ErpNoEncontrado) as e:
        erp.cliente(1)
    assert e.value.detalle == "Cliente no existe"


def test_validacion_400_es_datos_invalidos():
    erp = _cliente(400, {"error": {"code": "validation_error", "message": "monto inválido", "details": {}}})
    with pytest.raises(ErpDatosInvalidos) as e:
        erp.cliente(1)
    assert e.value.status == 400 and "monto" in e.value.detalle


def test_error_sin_mensaje_usa_el_codigo():
    erp = _cliente(409, {"error": {"code": "conflict"}})
    with pytest.raises(ErpConflicto) as e:
        erp.cliente(1)
    assert e.value.detalle == "conflict"


def test_formato_del_contrato_sigue_funcionando():
    erp = _cliente(409, {"detail": "ya existe"})
    with pytest.raises(ErpConflicto) as e:
        erp.cliente(1)
    assert e.value.detalle == "ya existe"
