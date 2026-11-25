"""POST /erp/eventos: firma, deduplicación y aviso al cliente por WhatsApp."""

import hashlib
import hmac
import json
from datetime import timedelta

import pytest
from sqlalchemy import select

from fuyu.canales.whatsapp.modelos import Mensaje
from fuyu.canales.whatsapp.cliente import ClienteSimulado as ClienteSimuladoBase
from fuyu.erp.cliente import get_fabrica_erp
from fuyu.erp.contrato import DecisionPago, PagoIn
from fuyu.erp.modelos import EventoRecibido
from fuyu.main import app
from fuyu.nucleo.modelos import Contacto, Tenant
from fuyu.nucleo.secretos import cifrar
from tests.conftest import AHORA, tenant_id
from tests.erp.conftest import D, HOY

SECRETO = "secreto-compartido-con-el-erp"
MARIA = "593982892471"


def firmar(cuerpo: bytes, secreto: str = SECRETO) -> dict:
    return {"X-ERP-Signature": "sha256=" + hmac.new(secreto.encode(), cuerpo, hashlib.sha256).hexdigest(),
            "Content-Type": "application/json"}


@pytest.fixture
def isp(db, erp):
    t = db.get(Tenant, tenant_id())
    t.erp_webhook_secreto_cifrado = cifrar(SECRETO)
    db.commit()
    app.dependency_overrides[get_fabrica_erp] = lambda: (lambda _t: erp)
    yield t
    app.dependency_overrides.pop(get_fabrica_erp, None)


@pytest.fixture
def maria(db, isp):
    """María conversó hace una hora (dentro de la ventana de 24 h de WhatsApp)."""
    c = Contacto(tenant_id=tenant_id(), telefono=MARIA, ultimo_mensaje_entrante=AHORA - timedelta(hours=1))
    db.add(c)
    db.commit()
    return c


def enviar(client, evento: dict, **kw):
    cuerpo = json.dumps(evento).encode()
    return client.post("/erp/eventos", content=cuerpo, headers=kw.pop("headers", None) or firmar(cuerpo))


def evento(id="evt-1", tipo="pago.aprobado", cliente_id=1, **datos):
    return {"id": id, "tipo": tipo, "ocurrido": "2026-11-11T15:00:00Z", "cliente_id": cliente_id,
            "datos": datos or {"pago_id": 77, "monto": 70.0}}


def salientes(db):
    db.expire_all()
    return [m.texto for m in db.scalars(select(Mensaje).where(Mensaje.direccion == "saliente").order_by(Mensaje.id))]


# ---------- Autenticidad ----------

def test_sin_secreto_configurado_se_rechaza(client, db, cliente_wa):
    cuerpo = json.dumps(evento()).encode()
    assert client.post("/erp/eventos", content=cuerpo, headers=firmar(cuerpo)).status_code == 401


def test_firma_incorrecta_o_ausente_se_rechaza(client, isp, maria, cliente_wa):
    assert enviar(client, evento(), headers=firmar(b"otro cuerpo")).status_code == 401
    assert enviar(client, evento(), headers=firmar(json.dumps(evento()).encode(), "secreto-equivocado")).status_code == 401
    assert client.post("/erp/eventos", json=evento()).status_code == 401
    assert cliente_wa.enviados == []


def test_exige_la_clave_de_api_del_isp(client, isp, cliente_wa):
    cuerpo = json.dumps(evento()).encode()
    r = client.post("/erp/eventos", content=cuerpo, headers={**firmar(cuerpo), "X-API-Key": "mala"})
    assert r.status_code == 401


def test_evento_mal_formado(client, isp, cliente_wa):
    cuerpo = json.dumps({"id": "x", "tipo": "pago.inventado"}).encode()
    assert client.post("/erp/eventos", content=cuerpo, headers=firmar(cuerpo)).status_code == 422


# ---------- Aviso al cliente ----------

def test_pago_aprobado_avisa_al_cliente_y_queda_en_el_historial(client, isp, maria, cliente_wa, db):
    r = enviar(client, evento())
    assert r.json() == {"status": "ok", "resultado": "notificado"}
    [(tel, msg)] = cliente_wa.enviados
    assert tel == MARIA and "validado" in msg.texto and "$70.00" in msg.texto
    assert salientes(db) == [msg.texto]


def test_el_reenvio_con_el_mismo_id_no_avisa_dos_veces(client, isp, maria, cliente_wa):
    assert enviar(client, evento()).json()["resultado"] == "notificado"
    assert enviar(client, evento()).json() == {"status": "ok", "duplicado": True}
    assert len(cliente_wa.enviados) == 1


def test_fuera_de_la_ventana_de_24_horas_no_se_envia(client, isp, maria, cliente_wa, db):
    maria.ultimo_mensaje_entrante = AHORA - timedelta(hours=30)
    db.commit()
    assert enviar(client, evento()).json()["resultado"] == "sin_ventana"
    assert cliente_wa.enviados == []


def test_cliente_que_nunca_escribio_al_bot_no_tiene_contacto(client, isp, cliente_wa):
    assert enviar(client, evento()).json()["resultado"] == "sin_contacto"


def test_eventos_sin_aviso(client, isp, maria, cliente_wa):
    assert enviar(client, evento("e1", "incidente.resuelto", cliente_id=None, zona="Centro")).json()["resultado"] == "sin_aviso"
    assert cliente_wa.enviados == []


def test_cliente_desconocido_para_el_erp_queda_registrado_como_error(client, isp, maria, cliente_wa, db):
    assert enviar(client, evento("e2", cliente_id=999)).json()["resultado"] == "error"
    assert db.scalar(select(EventoRecibido.resultado).where(EventoRecibido.evento_id == "e2")) == "error"


def test_los_eventos_de_un_isp_no_avisan_a_contactos_de_otro(client, isp, cliente_wa, db, client_superadmin):
    """Un contacto con el mismo teléfono en otro ISP no recibe el aviso."""
    otro = client_superadmin.post("/admin/tenants", json={"slug": "isp-b", "nombre": "ISP B", "agentes": ["ventas"]}).json()
    db.add(Contacto(tenant_id=otro["id"], telefono=MARIA, ultimo_mensaje_entrante=AHORA - timedelta(hours=1)))
    db.commit()
    assert enviar(client, evento()).json()["resultado"] == "sin_contacto"
    assert cliente_wa.enviados == []


# ---------- De punta a punta con el ERP simulado ----------

def test_cobranza_aprueba_el_pago_y_el_cliente_recibe_los_avisos(client, isp, maria, cliente_wa, erp, eventos):
    deuda = erp.estado_cuenta(1).deuda_total
    pago = erp.registrar_pago(PagoIn(cliente_id=1, monto=deuda, fecha_pago=HOY, banco="Banco Pichincha",
                                     nro_transaccion="TX-5555"))
    erp.decidir_pago(pago.id, DecisionPago(accion="aprobar", usuario="cobranza1"))
    for e in eventos():
        assert enviar(client, e).status_code == 200
    assert any("validado" in t for t in cliente_wa.textos())


@pytest.mark.parametrize("tipo,datos,esperado", [
    ("servicio.reactivado", {}, "activo nuevamente"),
    ("ticket.cerrado", {"ticket_id": 12}, "ticket #12 fue resuelto"),
])
def test_otros_avisos(client, isp, maria, cliente_wa, tipo, datos, esperado):
    enviar(client, evento("e-otro", tipo, **datos) if datos else {**evento("e-otro", tipo), "datos": {}})
    assert esperado in cliente_wa.textos()[0]


def test_pago_rechazado_explica_el_motivo(client, isp, maria, cliente_wa, erp, eventos):
    pago = erp.registrar_pago(PagoIn(cliente_id=1, monto=D("10"), fecha_pago=HOY, banco="Banco Pichincha",
                                     nro_transaccion="TX-6666"))
    erp.decidir_pago(pago.id, DecisionPago(accion="rechazar", motivo="El comprobante no coincide", usuario="cobranza1"))
    for e in eventos():
        enviar(client, e)
    assert "No pudimos validar su pago. Motivo: El comprobante no coincide." in cliente_wa.textos()[0]


# ---------- Plantillas HSM fuera de la ventana de 24 h ----------

@pytest.fixture
def fuera_de_ventana(maria, db):
    maria.ultimo_mensaje_entrante = AHORA - timedelta(hours=30)
    db.commit()
    return maria


def configurar_plantillas(db, aprobado="pago_aprobado_v1", rechazado="pago_rechazado_v1"):
    t = db.get(Tenant, tenant_id())
    t.plantilla_pago_aprobado, t.plantilla_pago_rechazado = aprobado, rechazado
    db.commit()


def test_pago_aprobado_fuera_de_ventana_usa_la_plantilla(client, isp, fuera_de_ventana, cliente_wa, db):
    configurar_plantillas(db)
    r = enviar(client, evento())
    assert r.json() == {"status": "ok", "resultado": "notificado_plantilla"}
    assert cliente_wa.plantillas == [(MARIA, "pago_aprobado_v1", "es", ["$70.00"])]
    assert cliente_wa.enviados == []  # texto libre no: Meta lo rechazaría fuera de ventana
    assert salientes(db) == ["[Plantilla pago_aprobado_v1] $70.00"]  # queda en el historial


def test_pago_rechazado_fuera_de_ventana_lleva_el_motivo(client, isp, fuera_de_ventana, cliente_wa, db):
    configurar_plantillas(db)
    assert enviar(client, evento("e-rech", "pago.rechazado", motivo="El comprobante no coincide")).json()["resultado"] == "notificado_plantilla"
    assert cliente_wa.plantillas == [(MARIA, "pago_rechazado_v1", "es", ["El comprobante no coincide"])]
    enviar(client, evento("e-rech2", "pago.rechazado", cliente_id=1, otro="x"))  # sin motivo del ERP
    assert cliente_wa.plantillas[-1][3] == ["sin detalle"]


def test_sin_plantilla_configurada_sigue_siendo_sin_ventana(client, isp, fuera_de_ventana, cliente_wa):
    assert enviar(client, evento()).json()["resultado"] == "sin_ventana"
    assert cliente_wa.plantillas == [] and cliente_wa.enviados == []


def test_la_plantilla_es_por_tipo_de_evento(client, isp, fuera_de_ventana, cliente_wa, db):
    configurar_plantillas(db, aprobado="pago_aprobado_v1", rechazado=None)
    assert enviar(client, evento("e1", "pago.rechazado", motivo="x")).json()["resultado"] == "sin_ventana"
    assert enviar(client, evento("e2", "servicio.reactivado")).json()["resultado"] == "sin_ventana"  # sin plantilla para ese evento
    assert enviar(client, evento("e3")).json()["resultado"] == "notificado_plantilla"


def test_dentro_de_la_ventana_se_prefiere_el_texto_libre(client, isp, maria, cliente_wa, db):
    configurar_plantillas(db)
    assert enviar(client, evento()).json()["resultado"] == "notificado"
    assert cliente_wa.plantillas == [] and "validado" in cliente_wa.textos()[0]


def test_si_meta_rechaza_la_plantilla_queda_como_error(client, isp, fuera_de_ventana, db):
    from fuyu.canales.whatsapp.cliente import ErrorWhatsApp, get_fabrica_clientes

    class Rechaza(ClienteSimuladoBase):
        def enviar_plantilla(self, *a, **k):
            raise ErrorWhatsApp(400, "Template name does not exist")

    app.dependency_overrides[get_fabrica_clientes] = lambda: (lambda _t: Rechaza())
    try:
        configurar_plantillas(db)
        assert enviar(client, evento()).json()["resultado"] == "error"
    finally:
        app.dependency_overrides.pop(get_fabrica_clientes, None)
