import re

import httpx
import pytest
from pydantic import ValidationError

from fuyu.agentes.ventas.calendario.reuniones import JitsiGenerador
from fuyu.canales.whatsapp.cliente import ClienteMeta, ErrorWhatsApp
from fuyu.canales.whatsapp.mensajes import Boton, Botones, FilaLista, Lista, Plantilla, SeccionLista, Texto

TEL = "593982892471"


def test_link_jitsi_sin_datos_del_cliente():
    links = {JitsiGenerador().generar() for _ in range(50)}
    assert len(links) == 50
    assert all(re.fullmatch(r"https://meet\.jit\.si/fuyu-[a-z0-9]{12}", l) for l in links)


# ---------- Payloads ----------

def test_payload_texto():
    assert Texto(texto="Hola").a_payload(TEL) == {
        "messaging_product": "whatsapp", "recipient_type": "individual", "to": TEL,
        "type": "text", "text": {"body": "Hola", "preview_url": True},
    }


def test_payload_botones():
    p = Botones(texto="¿Le sirve?", botones=[Boton(id="si", titulo="Sí"), Boton(id="no", titulo="No")]).a_payload(TEL)
    assert p["type"] == "interactive"
    assert p["interactive"] == {
        "type": "button",
        "body": {"text": "¿Le sirve?"},
        "action": {"buttons": [
            {"type": "reply", "reply": {"id": "si", "title": "Sí"}},
            {"type": "reply", "reply": {"id": "no", "title": "No"}},
        ]},
    }


def test_payload_lista():
    l = Lista(texto="Elija un horario", boton="Ver horarios", secciones=[
        SeccionLista(titulo="Viernes", filas=[FilaLista(id="h1", titulo="10:00", descripcion="30 min"),
                                              FilaLista(id="h2", titulo="10:30")]),
    ])
    p = l.a_payload(TEL)["interactive"]
    assert p["type"] == "list"
    assert p["action"]["button"] == "Ver horarios"
    assert p["action"]["sections"] == [{"title": "Viernes", "rows": [
        {"id": "h1", "title": "10:00", "description": "30 min"}, {"id": "h2", "title": "10:30"}]}]


def test_payload_plantilla():
    p = Plantilla(nombre="recordatorio_reunion", parametros=["María", "viernes 13 de noviembre, 10:00"]).a_payload(TEL)
    assert p["type"] == "template"
    assert p["template"] == {
        "name": "recordatorio_reunion",
        "language": {"code": "es"},
        "components": [{"type": "body", "parameters": [
            {"type": "text", "text": "María"}, {"type": "text", "text": "viernes 13 de noviembre, 10:00"}]}],
    }
    assert "components" not in Plantilla(nombre="hola").a_payload(TEL)["template"]


# ---------- Límites de Meta ----------

def test_maximo_3_botones():
    with pytest.raises(ValidationError):
        Botones(texto="x", botones=[Boton(id=str(i), titulo=f"B{i}") for i in range(4)])


def test_titulo_de_boton_maximo_20():
    with pytest.raises(ValidationError):
        Boton(id="a", titulo="x" * 21)


def test_botones_con_ids_repetidos():
    with pytest.raises(ValidationError):
        Botones(texto="x", botones=[Boton(id="a", titulo="Uno"), Boton(id="a", titulo="Dos")])


def test_lista_maximo_10_filas_en_total():
    filas = lambda n, p: [FilaLista(id=f"{p}{i}", titulo=f"{p}{i}") for i in range(n)]
    Lista(texto="x", boton="Ver", secciones=[SeccionLista(titulo="A", filas=filas(10, "a"))])
    with pytest.raises(ValidationError):
        Lista(texto="x", boton="Ver", secciones=[SeccionLista(titulo="A", filas=filas(6, "a")),
                                                 SeccionLista(titulo="B", filas=filas(5, "b"))])


def test_lista_titulo_de_fila_maximo_24():
    with pytest.raises(ValidationError):
        FilaLista(id="a", titulo="x" * 25)


def test_lista_varias_secciones_necesitan_titulo():
    with pytest.raises(ValidationError):
        Lista(texto="x", boton="Ver", secciones=[SeccionLista(filas=[FilaLista(id="a", titulo="a")]),
                                                 SeccionLista(filas=[FilaLista(id="b", titulo="b")])])


# ---------- Cliente de Meta (HTTP simulado) ----------

def _cliente(manejador):
    return ClienteMeta("TOKEN-SECRETO", "123456789", "v23.0",
                       http=httpx.Client(transport=httpx.MockTransport(manejador)), espera_base=0)


def test_cliente_meta_envia():
    vistos = []

    def manejador(req: httpx.Request):
        vistos.append(req)
        return httpx.Response(200, json={"messages": [{"id": "wamid.ABC"}]})

    assert _cliente(manejador).enviar(TEL, Texto(texto="Hola")) == "wamid.ABC"
    req = vistos[0]
    assert str(req.url) == "https://graph.facebook.com/v23.0/123456789/messages"
    assert req.headers["Authorization"] == "Bearer TOKEN-SECRETO"
    assert b'"to":"593982892471"' in req.content


def test_cliente_meta_reintenta_errores_temporales():
    respuestas = iter([httpx.Response(503), httpx.Response(429),
                       httpx.Response(200, json={"messages": [{"id": "wamid.OK"}]})])
    assert _cliente(lambda req: next(respuestas)).enviar(TEL, Texto(texto="Hola")) == "wamid.OK"


def test_cliente_meta_no_reintenta_errores_definitivos():
    llamadas = []

    def manejador(req):
        llamadas.append(req)
        return httpx.Response(400, json={"error": {"message": "Invalid parameter"}})

    with pytest.raises(ErrorWhatsApp) as e:
        _cliente(manejador).enviar(TEL, Texto(texto="Hola"))
    assert e.value.status == 400
    assert len(llamadas) == 1
    assert "TOKEN-SECRETO" not in str(e.value)


def test_cliente_meta_se_rinde_tras_reintentos():
    with pytest.raises(ErrorWhatsApp) as e:
        _cliente(lambda req: httpx.Response(500)).enviar(TEL, Texto(texto="Hola"))
    assert e.value.status == 500
