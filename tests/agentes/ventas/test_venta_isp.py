"""Ventas de ISP: horarios de instalación, guardas de la orden y seguimiento de prospectos que dejaron la venta a medias."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from fuyu.agentes.ventas.seguimiento import MENSAJE, enviar_seguimientos
from fuyu.canales.whatsapp.cliente import ClienteSimulado
from fuyu.canales.whatsapp.modelos import Mensaje
from fuyu.nucleo.modelos import Contacto
from tests.gateway.conftest import contacto, erp_mock, gateway, tenant  # noqa: F401  (fixtures)

PROSPECTO = {"nombre": "Ana Lema", "direccion": "Av. Amazonas 1-23", "plan_id": 2}
ECUADOR = timezone(timedelta(hours=-5))
TEL = "593987654321"


def venta(gateway, **kw):  # noqa: F811
    gw = gateway("ventas", telefono=TEL, **kw)
    assert gw.ejecutar("crear_prospecto", PROSPECTO).ok
    return gw


# ---------- Horarios ----------

def test_horarios_de_instalacion_en_una_zona_con_cobertura(erp_mock):
    h = erp_mock.horarios_instalacion("Latacunga Centro")
    assert len(h) == 8 and all(x.zona == "Latacunga Centro" for x in h)
    assert all(x.inicio.weekday() < 5 and x.inicio.hour in (9, 14) and x.fin - x.inicio == timedelta(hours=2) for x in h)
    assert min(x.inicio for x in h).date() > __import__("datetime").date(2026, 11, 11)  # siempre a partir de mañana
    assert erp_mock.horarios_instalacion("Zona inventada") == []


def test_un_horario_tomado_ya_no_se_ofrece_ni_se_puede_tomar_otra_vez(gateway):
    gw = venta(gateway)
    primero = gw.ejecutar("consultar_horarios_instalacion", {"zona": "Latacunga Centro"}).datos[0]["inicio"]
    assert gw.ejecutar("crear_orden_instalacion", {"plan_id": 2, "fecha_visita": primero}).datos["estado"] == "agendada"
    ofrecidos = [h["inicio"] for h in gw.ejecutar("consultar_horarios_instalacion", {"zona": "Latacunga Centro"}).datos]
    assert primero not in ofrecidos

    otro = gateway("ventas", telefono="593987654322", conversacion="conv-2")
    otro.ejecutar("crear_prospecto", {**PROSPECTO, "nombre": "Luis Mena"})
    r = otro.ejecutar("crear_orden_instalacion", {"plan_id": 2, "fecha_visita": primero})
    assert (r.ok, r.codigo) == (False, "rechazado_por_erp") and "ya fue tomado" in r.mensaje


# ---------- Guardas de la orden ----------

def test_planes_de_empresa_los_cierra_una_persona(gateway):
    gw = venta(gateway)
    r = gw.ejecutar("crear_orden_instalacion", {"plan_id": 4})  # Empresa 300
    assert (r.ok, r.codigo) == (False, "requiere_humano") and "pasar_a_humano" in r.mensaje


def test_plan_descontinuado_no_se_puede_contratar(gateway):
    gw = venta(gateway)
    assert gw.ejecutar("crear_orden_instalacion", {"plan_id": 5}).codigo == "plan_no_vigente"
    assert gw.ejecutar("crear_orden_instalacion", {"plan_id": 999}).codigo == "plan_no_vigente"


def test_la_orden_marca_al_contacto_para_no_hacerle_seguimiento(gateway, db):
    gw = venta(gateway)
    assert gw.contexto.contacto.ventas_orden_en is None
    assert gw.ejecutar("crear_orden_instalacion", {"plan_id": 2}).datos["estado"] == "pendiente"
    db.expire_all()
    assert db.get(Contacto, gw.contexto.contacto.id).ventas_orden_en is not None


# ---------- Seguimiento ----------

AHORA = datetime(2026, 11, 11, 15, 0, tzinfo=timezone.utc)  # 10:00 en Ecuador


@pytest.fixture
def prospecto(db, tenant):  # noqa: F811
    tenant.agentes = ["ventas"]
    c = Contacto(tenant_id=tenant.id, telefono=TEL, agente_activo="ventas", ultimo_mensaje_entrante=AHORA - timedelta(hours=5))
    db.add(c)
    db.commit()
    return c


def correr(db, ahora=AHORA):
    wa = ClienteSimulado()
    n = enviar_seguimientos(db, ahora, lambda _t: wa)
    return n, wa


def test_se_le_escribe_una_sola_vez(db, prospecto):
    n, wa = correr(db)
    assert n == 1 and wa.enviados[0][0] == TEL and wa.textos() == [MENSAJE]
    assert db.scalars(select(Mensaje).where(Mensaje.direccion == "saliente")).one().texto == MENSAJE
    assert correr(db)[0] == 0  # no insiste


@pytest.mark.parametrize("cambio", [
    {"ventas_orden_en": AHORA - timedelta(hours=1)},  # ya tiene su orden
    {"modo": "humano"},  # lo atiende una persona
    {"agente_activo": "soporte"},  # no era una venta
    {"ultimo_mensaje_entrante": AHORA - timedelta(minutes=30)},  # todavía está conversando
    {"ultimo_mensaje_entrante": AHORA - timedelta(hours=21)},  # muy cerca del cierre de la ventana de 24 h de WhatsApp
    {"ultimo_mensaje_entrante": AHORA - timedelta(hours=25)},  # fuera de la ventana de WhatsApp
    {"seguimiento_en": AHORA - timedelta(hours=1)},  # ya se le escribió
])
def test_casos_en_que_no_se_le_escribe(db, prospecto, cambio):
    for k, v in cambio.items():
        setattr(prospecto, k, v)
    db.commit()
    assert correr(db)[0] == 0


def test_no_se_escribe_de_madrugada_ni_de_noche(db, prospecto):
    madrugada = datetime(2026, 11, 11, 9, 0, tzinfo=timezone.utc)  # 04:00 en Ecuador
    prospecto.ultimo_mensaje_entrante = madrugada - timedelta(hours=5)
    db.commit()
    assert correr(db, madrugada)[0] == 0
    assert correr(db, datetime(2026, 11, 12, 2, 0, tzinfo=timezone.utc))[0] == 0  # 21:00


def test_isp_sin_ventas_o_inactivo_no_recibe_seguimientos(db, prospecto, tenant):  # noqa: F811
    tenant.agentes = ["pagos"]
    db.commit()
    assert correr(db)[0] == 0


# ---------- Horario y ventana (LOTE 1 del endurecimiento) ----------

@pytest.mark.parametrize("hace,esperado", [
    (timedelta(minutes=59), 0), (timedelta(hours=1, minutes=1), 1),
    (timedelta(hours=19, minutes=59), 1), (timedelta(hours=20, minutes=1), 0),
])
def test_solo_entre_1_y_20_horas_despues_del_ultimo_mensaje(db, prospecto, hace, esperado):
    prospecto.ultimo_mensaje_entrante = AHORA - hace
    db.commit()
    assert correr(db)[0] == esperado


@pytest.mark.parametrize("utc,esperado", [
    (datetime(2026, 11, 11, 13, 29, tzinfo=timezone.utc), 0),  # 08:29 en Ecuador
    (datetime(2026, 11, 11, 13, 30, tzinfo=timezone.utc), 1),  # 08:30
    (datetime(2026, 11, 12, 0, 30, tzinfo=timezone.utc), 1),  # 19:30 (ya es el día siguiente en UTC)
    (datetime(2026, 11, 12, 0, 31, tzinfo=timezone.utc), 0),  # 19:31
])
def test_horario_comercial_08_30_a_19_30_hora_del_isp(db, prospecto, utc, esperado):
    prospecto.ultimo_mensaje_entrante = utc - timedelta(hours=5)
    db.commit()
    assert correr(db, utc)[0] == esperado


def test_cada_isp_se_mide_con_su_propio_reloj(db, prospecto, tenant):  # noqa: F811
    """15:00 UTC son las 10:00 en Ecuador (dentro del horario) pero las 00:00 en Tokio (fuera)."""
    tenant.zona_horaria = "Asia/Tokyo"
    db.commit()
    assert correr(db)[0] == 0
    tenant.zona_horaria = "America/Guayaquil"
    db.commit()
    assert correr(db)[0] == 1
