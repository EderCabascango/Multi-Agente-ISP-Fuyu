"""«Hoy» de un comprobante es el día del ISP, no el de UTC (P0b)."""

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from fuyu.agentes.pagos.modelos import Comprobante
from fuyu.canales.whatsapp.mensajes import MensajeEntrante
from fuyu.nucleo.modelos import Tenant
from tests.agentes.pagos.conftest import MARIA, chat, cuentas, lectura, verificado, wa  # noqa: F401  (fixtures)
from tests.conftest import tenant_id
from tests.orquestador.conftest import erp_mock, isp_completo  # noqa: F401
from tests.orquestador.fake import ModeloFalso, dice
from fuyu.orquestador.llm import RespuestaLLM

# 02:00 UTC del 12-nov = 21:00 del 11-nov en Ecuador (UTC-5)
NOCHE_EC = datetime(2026, 11, 12, 2, 0, tzinfo=timezone.utc)


def enviar(c, recibido, fecha, db) -> dict:
    llm_guion = [RespuestaLLM(texto=lectura(fecha=fecha)), dice("¿Correcto?")]
    c.orq._llm.guion["grande"][:] = llm_guion
    msg = MensajeEntrante(message_id=f"w-{fecha}-{recibido:%H}", telefono=MARIA, tipo="image", texto=None, media_id="m1", recibido=recibido)
    c.enviar(msg)
    db.expire_all()
    fila = db.scalars(select(Comprobante).order_by(Comprobante.id.desc())).first()
    return {h["codigo"] for h in fila.validaciones["hallazgos"]}


def test_a_las_9_de_la_noche_en_ecuador_el_dia_sigue_siendo_el_de_hoy(chat, db, cuentas, verificado):  # noqa: F811
    verificado()
    c = chat(ModeloFalso())
    codigos = enviar(c, NOCHE_EC, "2026-11-11", db)  # el pago de hoy (hora local)
    assert "fecha_futura" not in codigos and "fecha_antigua" not in codigos


def test_con_la_fecha_de_utc_seria_un_falso_negativo_de_fecha_futura(chat, db, cuentas, verificado):  # noqa: F811
    verificado()
    """El 12-nov todavía no existe en Ecuador a las 21:00 del 11-nov: un comprobante con esa fecha es del futuro."""
    codigos = enviar(chat(ModeloFalso()), NOCHE_EC, "2026-11-12", db)
    assert "fecha_futura" in codigos


def test_cada_isp_usa_su_zona(chat, db, cuentas, verificado):  # noqa: F811
    verificado()
    db.get(Tenant, tenant_id()).zona_horaria = "Asia/Tokyo"  # en ese instante allá ya es 12-nov 11:00
    db.commit()
    codigos = enviar(chat(ModeloFalso()), NOCHE_EC, "2026-11-12", db)
    assert "fecha_futura" not in codigos


def test_la_zona_es_obligatoriamente_valida_en_la_api(client_superadmin):
    t = client_superadmin.post("/admin/tenants", json={"slug": "isp-zona", "nombre": "ISP Zona", "agentes": ["ventas"]}).json()
    assert (t["zona_horaria"], t["pais"]) == ("America/Guayaquil", "EC")
    ok = client_superadmin.patch(f"/admin/tenants/{t['id']}", json={"zona_horaria": "America/Bogota", "pais": "CO"})
    assert ok.status_code == 200 and (ok.json()["zona_horaria"], ok.json()["pais"]) == ("America/Bogota", "CO")
    for malo in ({"zona_horaria": "Mars/Olympus"}, {"zona_horaria": "UTC-5"}, {"pais": "ecuador"}, {"pais": "ec"}):
        assert client_superadmin.patch(f"/admin/tenants/{t['id']}", json=malo).status_code == 422


def test_una_zona_corrupta_en_la_base_no_rompe_el_servicio(db):
    t = db.get(Tenant, tenant_id())
    t.zona_horaria = "zona/que/no/existe"
    assert str(t.zona) == "America/Guayaquil"
    t.zona_horaria = "America/Guayaquil"
