import hashlib
import hmac
import json

import pytest
from sqlalchemy import select, update

from fuyu.canales.whatsapp.modelos import Mensaje
from fuyu.nucleo.modelos import Contacto, Tenant

from tests.conftest import tenant_id

SECRETO = "secreto-de-test"


def firmar(cuerpo: bytes, secreto: str = SECRETO) -> str:
    return "sha256=" + hmac.new(secreto.encode(), cuerpo, hashlib.sha256).hexdigest()


def payload(*mensajes, phone_number_id="123456789", nombre="María José", desde="593982892471"):
    return {
        "object": "whatsapp_business_account",
        "entry": [{
            "id": "WABA_ID",
            "changes": [{
                "field": "messages",
                "value": {
                    "messaging_product": "whatsapp",
                    "metadata": {"display_phone_number": "593999999999", "phone_number_id": phone_number_id},
                    "contacts": [{"profile": {"name": nombre}, "wa_id": desde}],
                    "messages": list(mensajes),
                },
            }],
        }],
    }


def texto(body, id="wamid.1", desde="593982892471"):
    return {"from": desde, "id": id, "timestamp": "1762866000", "type": "text", "text": {"body": body}}


def enviar(client, datos, firma=None):
    cuerpo = json.dumps(datos).encode()
    return client.post("/webhook", content=cuerpo, headers={
        "Content-Type": "application/json",
        "X-Hub-Signature-256": firma if firma is not None else firmar(cuerpo),
    })


# ---------- Verificación (GET) ----------

def test_verificacion_correcta(client):
    r = client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "verificar-de-test",
                                        "hub.challenge": "1158201444"})
    assert r.status_code == 200
    assert r.text == "1158201444"


@pytest.mark.parametrize("params", [
    {"hub.mode": "subscribe", "hub.verify_token": "otro", "hub.challenge": "x"},
    {"hub.mode": "unsubscribe", "hub.verify_token": "verificar-de-test", "hub.challenge": "x"},
    {},
])
def test_verificacion_incorrecta(client, params):
    assert client.get("/webhook", params=params).status_code == 403


# ---------- Firma ----------

def test_firma_invalida(client, cliente_wa):
    assert enviar(client, payload(texto("Hola")), firma=firmar(b"otro cuerpo")).status_code == 401
    assert enviar(client, payload(texto("Hola")), firma="").status_code == 401
    assert enviar(client, payload(texto("Hola")), firma=firmar(b"x", "secreto-falso")).status_code == 401
    assert cliente_wa.enviados == []


def test_json_invalido(client, cliente_wa):
    cuerpo = b"{no es json"
    r = client.post("/webhook", content=cuerpo, headers={"X-Hub-Signature-256": firmar(cuerpo)})
    assert r.status_code == 400


# ---------- Procesamiento ----------

def test_mensaje_de_texto_hace_eco(client, cliente_wa, db):
    r = enviar(client, payload(texto("Hola, probé el demo")))
    assert r.status_code == 200
    assert cliente_wa.enviados[0][0] == "593982892471"
    assert cliente_wa.textos() == ["Eco: Hola, probé el demo"]
    assert cliente_wa.leidos == ["wamid.1"]

    contacto = db.scalar(select(Contacto))
    assert contacto.telefono == "593982892471"
    assert contacto.tenant_id == tenant_id()
    assert contacto.ultimo_mensaje_entrante is not None
    historial = db.scalars(select(Mensaje).order_by(Mensaje.id)).all()
    assert [(m.direccion, m.texto) for m in historial] == [
        ("entrante", "Hola, probé el demo"), ("saliente", "Eco: Hola, probé el demo")]
    assert historial[0].wa_message_id == "wamid.1"
    assert historial[1].wa_message_id.startswith("sim-")


def test_mensaje_duplicado_se_ignora(client, cliente_wa, db):
    datos = payload(texto("Hola", id="wamid.DUP"))
    assert enviar(client, datos).status_code == 200
    assert enviar(client, datos).status_code == 200  # Meta lo reenvía
    assert len(cliente_wa.enviados) == 1
    assert len(db.scalars(select(Mensaje).where(Mensaje.direccion == "entrante")).all()) == 1


def test_varios_mensajes_en_un_payload(client, cliente_wa):
    enviar(client, payload(texto("uno", id="w1"), texto("dos", id="w2")))
    assert cliente_wa.textos() == ["Eco: uno", "Eco: dos"]


def test_respuesta_de_boton(client, cliente_wa):
    m = {"from": "593982892471", "id": "w-btn", "timestamp": "1762866000", "type": "interactive",
         "interactive": {"type": "button_reply", "button_reply": {"id": "op_2", "title": "Opción 2"}}}
    enviar(client, payload(m))
    assert cliente_wa.textos() == ["Eco: eligió «Opción 2» (id: op_2)"]


def test_respuesta_de_lista(client, cliente_wa):
    m = {"from": "593982892471", "id": "w-list", "timestamp": "1762866000", "type": "interactive",
         "interactive": {"type": "list_reply", "list_reply": {"id": "h_3", "title": "Horario 3",
                                                               "description": "30 minutos"}}}
    enviar(client, payload(m))
    assert cliente_wa.textos() == ["Eco: eligió «Horario 3» (id: h_3)"]


def test_mensaje_no_soportado(client, cliente_wa):
    m = {"from": "593982892471", "id": "w-img", "timestamp": "1762866000", "type": "image",
         "image": {"id": "MEDIA_ID", "mime_type": "image/jpeg"}}
    enviar(client, payload(m))
    assert "solo puedo leer mensajes de texto" in cliente_wa.textos()[0]


def test_estados_de_entrega_no_responden(client, cliente_wa, db):
    datos = {"object": "whatsapp_business_account", "entry": [{"id": "X", "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp", "metadata": {"phone_number_id": "123456789"},
        "statuses": [{"id": "wamid.X", "status": "delivered", "recipient_id": "593982892471"}]}}]}]}
    assert enviar(client, datos).status_code == 200
    assert cliente_wa.enviados == []
    assert db.scalar(select(Contacto)) is None


def test_numero_sin_tenant_se_ignora(client, cliente_wa, db):
    enviar(client, payload(texto("Hola"), phone_number_id="999"))
    assert cliente_wa.enviados == []
    assert db.scalar(select(Contacto)) is None


def test_tenant_inactivo_no_responde(client, cliente_wa, db):
    db.execute(update(Tenant).where(Tenant.slug == "fuyu").values(activo=False))
    db.commit()
    enviar(client, payload(texto("Hola")))
    assert cliente_wa.enviados == []


def test_mensaje_interactivo_de_prueba(client, cliente_wa):
    enviar(client, payload(texto("botones")))
    _, msg = cliente_wa.enviados[0]
    assert msg.tipo == "botones" and len(msg.botones) == 3


def test_error_al_enviar_no_rompe_y_queda_registrado(client, db):
    from fuyu.main import app
    from fuyu.canales.whatsapp.cliente import ClienteSimulado, ErrorWhatsApp, get_fabrica_clientes

    class ClienteQueFalla(ClienteSimulado):
        def enviar(self, telefono, mensaje):
            raise ErrorWhatsApp(400, "Recipient not in allowed list")

    app.dependency_overrides[get_fabrica_clientes] = lambda: (lambda tenant: ClienteQueFalla())
    try:
        assert enviar(client, payload(texto("Hola"))).status_code == 200
    finally:
        app.dependency_overrides.pop(get_fabrica_clientes, None)
    saliente = db.scalar(select(Mensaje).where(Mensaje.direccion == "saliente"))
    assert saliente.wa_message_id is None
    assert "Recipient not in allowed list" in saliente.datos["error"]
