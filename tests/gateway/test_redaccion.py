"""La auditoría de herramientas no guarda cédulas, cuentas ni tarjetas en claro."""

import pytest
from sqlalchemy import select

from fuyu.gateway.modelos import LlamadaHerramienta
from fuyu.gateway.redaccion import redactar, redactar_texto
from tests.gateway.conftest import MARIA, contacto, erp_mock, gateway, tenant  # noqa: F401  (fixtures)


@pytest.mark.parametrize("entrada,esperado", [
    ("1802345678", "******5678"),  # cédula
    ("1802345678001", "*********8001"),  # RUC
    ("2200123456", "******3456"),  # cuenta bancaria
    ("4111 1111 1111 1111", "**** **** **** 1111"),  # tarjeta en grupos
    ("4111-1111-1111-1111", "****-****-****-1111"),
    ("4111111111111111", "************1111"),  # tarjeta seguida
    ("593982892471", "********2471"),  # teléfono
    ("mi cédula es 1802345678, gracias", "mi cédula es ******5678, gracias"),
])
def test_enmascara_dejando_solo_los_ultimos_4_digitos(entrada, esperado):
    assert redactar_texto(entrada) == esperado


@pytest.mark.parametrize("intacto", [
    "2026-11-11", "2026-11-11T15:00:00Z", "70.00", "TX-778899", "Banco Pichincha", "Hogar 100", "ticket 12", "12345", "",
])
def test_no_toca_fechas_montos_ni_referencias_cortas(intacto):
    assert redactar_texto(intacto) == intacto


def test_redacta_dentro_de_estructuras_y_por_nombre_de_campo():
    r = redactar({"cedula": "1802345678", "ruc": 1802345678001, "cuenta_destino": "****3456", "cuenta": "1234",
                  "datos": [{"nota": "tarjeta 4111 1111 1111 1111"}], "monto": "70.00", "plan_id": 2, "ok": True, "x": None})
    assert r == {"cedula": "******5678", "ruc": "*********8001", "cuenta_destino": "****3456", "cuenta": "****",
                 "datos": [{"nota": "tarjeta **** **** **** 1111"}], "monto": "70.00", "plan_id": 2, "ok": True, "x": None}


def test_es_idempotente():
    una = redactar({"cedula": "1802345678", "nota": "tarjeta 4111 1111 1111 1111"})
    assert redactar(una) == una


def test_no_modifica_el_original():
    original = {"cedula": "1802345678"}
    redactar(original)
    assert original == {"cedula": "1802345678"}


def test_lo_que_se_audita_nunca_lleva_los_datos_en_claro(gateway, db):
    gw = gateway("ventas", telefono="593987654321")
    r = gw.ejecutar("crear_prospecto", {"nombre": "Ana Lema", "cedula": "1802345678", "direccion": "Av. Amazonas 1-23, tel 0982892471"})
    assert r.ok  # la herramienta SÍ recibió la cédula completa: la redacción es solo de lo que se guarda
    fila = db.scalars(select(LlamadaHerramienta).where(LlamadaHerramienta.herramienta == "crear_prospecto")).one()
    assert fila.argumentos["cedula"] == "******5678"
    assert "1802345678" not in str(fila.argumentos) and "0982892471" not in str(fila.argumentos)
    assert fila.argumentos["nombre"] == "Ana Lema"  # lo demás se conserva: la auditoría sigue siendo útil


def test_los_pagos_se_auditan_sin_la_cuenta_pero_con_lo_necesario(gateway, db):
    gw = gateway("pagos")
    gw.ejecutar("identificar_cliente")
    gw.ejecutar("registrar_pago", {"monto": "35.00", "fecha_pago": "2026-11-11", "banco": "Banco Pichincha",
                                   "nro_transaccion": "TX-9001", "cuenta_destino": "2200123456"})
    a = db.scalars(select(LlamadaHerramienta).where(LlamadaHerramienta.herramienta == "registrar_pago")).one().argumentos
    assert a["cuenta_destino"] == "******3456" and a["nro_transaccion"] == "TX-9001" and a["monto"] == "35.00"


def test_el_detalle_de_los_errores_tambien_se_redacta(gateway, db):
    gw = gateway("pagos")
    gw.ejecutar("consultar_estado_cuenta")  # sin identificar: error con mensaje
    gw.ejecutar("registrar_pago", {"monto": "x", "fecha_pago": "2026-11-11", "banco": "B", "nro_transaccion": "1802345678"})
    for f in db.scalars(select(LlamadaHerramienta)):
        assert "1802345678" not in (f.detalle or "")
