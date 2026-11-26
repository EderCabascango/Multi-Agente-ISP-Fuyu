"""Lo que rodea al agente de pagos: imágenes en el webhook, descarga desde Meta y configuración de cuentas por ISP."""

import httpx
import pytest

from fuyu.canales.whatsapp.cliente import ClienteMeta, ErrorWhatsApp
from fuyu.canales.whatsapp.mensajes import extraer_mensajes


def payload_imagen(**img) -> dict:
    return {"entry": [{"changes": [{"field": "messages", "value": {
        "metadata": {"phone_number_id": "123456789"},
        "messages": [{"id": "wamid.1", "from": "593982892471", "timestamp": "1731326400", "type": "image",
                      "image": {"id": "MEDIA-9", "mime_type": "image/jpeg", **img}}]}}]}]}


def test_el_webhook_extrae_el_id_de_la_imagen_y_su_pie_de_foto():
    [m] = extraer_mensajes(payload_imagen(caption="Pago de noviembre"))
    assert (m.tipo, m.media_id, m.texto) == ("image", "MEDIA-9", "Pago de noviembre")
    [sin_pie] = extraer_mensajes(payload_imagen())
    assert sin_pie.texto is None and sin_pie.media_id == "MEDIA-9"


def cliente_meta(manejador) -> ClienteMeta:
    http = httpx.Client(transport=httpx.MockTransport(manejador))
    return ClienteMeta("tok", "123456789", http=http, reintentos=0, espera_base=0)


def test_descarga_de_medios_en_dos_pasos_con_el_token():
    vistos = []

    def manejador(req: httpx.Request) -> httpx.Response:
        vistos.append((str(req.url), req.headers.get("Authorization")))
        if "lookaside" in str(req.url):
            return httpx.Response(200, content=b"BYTES", headers={"content-type": "image/jpeg"})
        return httpx.Response(200, json={"url": "https://lookaside.fbsbx.com/x", "mime_type": "image/png", "file_size": 5})

    contenido, mime = cliente_meta(manejador).descargar_media("MEDIA-9")
    assert (contenido, mime) == (b"BYTES", "image/png")
    assert vistos == [("https://graph.facebook.com/v23.0/MEDIA-9", "Bearer tok"),
                      ("https://lookaside.fbsbx.com/x", "Bearer tok")]


def test_descarga_rechaza_archivos_enormes_y_errores():
    grande = cliente_meta(lambda r: httpx.Response(200, json={"url": "https://x/y", "file_size": 50_000_000}))
    with pytest.raises(ErrorWhatsApp, match="demasiado grande"):
        grande.descargar_media("M")
    caido = cliente_meta(lambda r: httpx.Response(404, text="no existe"))
    with pytest.raises(ErrorWhatsApp):
        caido.descargar_media("M")


def test_admin_configura_las_cuentas_del_isp_y_puede_contratar_pagos(client_superadmin):
    t = client_superadmin.post("/admin/tenants", json={"slug": "isp-pagos", "nombre": "ISP Pagos", "agentes": ["pagos"]})
    assert t.status_code == 201 and t.json()["agentes"] == ["pagos"] and t.json()["cuentas_pago"] == []
    r = client_superadmin.patch(f"/admin/tenants/{t.json()['id']}", json={
        "cuentas_pago": [{"banco": "Banco Pichincha", "cuenta": "2200123456", "titular": "ISP Pagos S.A."}]})
    assert r.json()["cuentas_pago"][0]["cuenta"] == "2200123456"
    mala = client_superadmin.patch(f"/admin/tenants/{t.json()['id']}", json={"cuentas_pago": [{"banco": "B", "cuenta": "1"}]})
    assert mala.status_code == 422


def test_plantilla_hsm_por_la_api_de_meta():
    vistos = []

    def manejador(req: httpx.Request) -> httpx.Response:
        vistos.append(req)
        return httpx.Response(200, json={"messages": [{"id": "wamid.TPL"}]})

    c = cliente_meta(manejador)
    assert c.enviar_plantilla("593982892471", "pago_aprobado_v1", "es", ["$70.00"]) == "wamid.TPL"
    cuerpo = __import__("json").loads(vistos[0].content)
    assert cuerpo == {"messaging_product": "whatsapp", "recipient_type": "individual", "to": "593982892471", "type": "template",
                      "template": {"name": "pago_aprobado_v1", "language": {"code": "es"},
                                   "components": [{"type": "body", "parameters": [{"type": "text", "text": "$70.00"}]}]}}
    c.enviar_plantilla("593982892471", "sin_parametros", "es_EC", [])
    assert "components" not in __import__("json").loads(vistos[1].content)["template"]
    assert str(vistos[0].url).endswith("/123456789/messages")


def test_admin_configura_las_plantillas(client_superadmin):
    t = client_superadmin.post("/admin/tenants", json={"slug": "isp-hsm", "nombre": "ISP HSM", "agentes": ["pagos"]}).json()
    assert (t["plantilla_pago_aprobado"], t["plantilla_idioma"]) == (None, "es")
    r = client_superadmin.patch(f"/admin/tenants/{t['id']}", json={"plantilla_pago_aprobado": "pago_aprobado_v1",
                                                                  "plantilla_pago_rechazado": "pago_rechazado_v1", "plantilla_idioma": "es_EC"})
    assert r.json()["plantilla_pago_aprobado"] == "pago_aprobado_v1" and r.json()["plantilla_idioma"] == "es_EC"
    assert t["plantilla_codigo_verificacion"] is None  # sin ella, el código de un solo uso solo llega dentro de las 24 h
    r = client_superadmin.patch(f"/admin/tenants/{t['id']}", json={"plantilla_codigo_verificacion": "codigo_verificacion"})
    assert r.json()["plantilla_codigo_verificacion"] == "codigo_verificacion"
    for malo in ({"plantilla_pago_aprobado": "Pago Aprobado"}, {"plantilla_idioma": "español"},
                 {"plantilla_codigo_verificacion": "Código 1"}):
        assert client_superadmin.patch(f"/admin/tenants/{t['id']}", json=malo).status_code == 422
