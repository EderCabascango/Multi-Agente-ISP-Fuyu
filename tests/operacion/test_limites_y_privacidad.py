"""Control de costos (límite por número y por ISP), aviso de privacidad y derechos del titular."""

import pytest
from sqlalchemy import select

from fuyu.nucleo.modelos import Contacto, Tenant
from fuyu.canales.whatsapp.modelos import Mensaje
from fuyu.gateway.modelos import LlamadaHerramienta
from fuyu.agentes.pagos.modelos import Comprobante
from fuyu.orquestador import avisos, uso
from fuyu.orquestador.limites import AVISAR, IGNORAR, PERMITIDO, Limitador
from fuyu.orquestador.modelos import UsoLlm
from fuyu.orquestador.orquestador import AVISO_PRIVACIDAD, LIMITE_DE_USO, LIMITE_RAPIDO
from tests.conftest import tenant_id
from tests.operacion.conftest import AHORA, MARIA, operar  # noqa: F401  (fixtures)
from fuyu.identidad.modelos import Verificacion
from tests.orquestador.fake import ModeloFalso, clasif, dice, llama


# ---------- Límite por número ----------

def test_limitador_permite_avisa_una_vez_e_ignora_el_resto():
    t = [1000.0]
    lim = Limitador(por_minuto=3, por_dia=100, reloj=lambda: t[0])
    assert [lim.revisar(1, "593") for _ in range(6)] == [PERMITIDO] * 3 + [AVISAR, IGNORAR, IGNORAR]
    assert lim.revisar(1, "594") == PERMITIDO  # otro número no se ve afectado
    assert lim.revisar(2, "593") == PERMITIDO  # ni el mismo número en otro ISP
    t[0] += 61
    assert lim.revisar(1, "593") == PERMITIDO  # nuevo minuto


def test_limite_diario():
    lim = Limitador(por_minuto=100, por_dia=5, reloj=lambda: 5000.0)
    assert [lim.revisar(1, "593") for _ in range(7)] == [PERMITIDO] * 5 + [AVISAR, IGNORAR]


def test_limitador_con_redis():
    import fakeredis
    lim = Limitador(2, 100, redis=fakeredis.FakeRedis(decode_responses=True), reloj=lambda: 7000.0)
    assert [lim.revisar(1, "593") for _ in range(4)] == [PERMITIDO, PERMITIDO, AVISAR, IGNORAR]


def test_el_spam_no_gasta_el_modelo(operar):
    llm = ModeloFalso(pequeno=[clasif("otro")] * 2)
    o = operar(llm, privacidad=False, limitador=Limitador(2, 100, reloj=lambda: 1.0))
    assert len(o.enviar("hola", wamid="a")) == 1 and len(o.enviar("hola", wamid="b")) == 1
    assert o.enviar("hola", wamid="c") == [LIMITE_RAPIDO]
    assert o.enviar("hola", wamid="d") == [] and o.enviar("hola", wamid="e") == []
    assert len(llm.de("pequeno")) == 2


# ---------- Límite de consumo del ISP ----------

def test_se_mide_el_consumo_por_mensaje_y_acumula_en_el_mes(operar, db):
    o = operar(ModeloFalso(pequeno=[clasif("otro")] * 2, tokens=(100, 20)), privacidad=False)
    o.enviar("hola", wamid="a")
    o.enviar("hola otra vez", wamid="b")
    u = db.scalars(select(UsoLlm)).one()
    assert (u.periodo, u.tokens_entrada, u.tokens_salida, u.llamadas, u.mensajes) == ("2026-11", 200, 40, 2, 2)


def test_al_llegar_al_limite_mensual_pasa_a_una_persona_sin_gastar_mas(operar, db):
    db.get(Tenant, tenant_id()).limite_tokens_mes = 150
    db.commit()
    llm = ModeloFalso(pequeno=[clasif("otro")] * 3, tokens=(100, 20))
    o = operar(llm, privacidad=False)
    assert len(o.enviar("hola", wamid="a")) == 1  # 120 tokens: aún dentro del límite
    assert not uso.excede_limite(db, db.get(Tenant, tenant_id()), AHORA)
    o.enviar("otra", wamid="b")  # 240: se pasó
    assert o.enviar("una más", wamid="c", telefono="593991111111")[-1] == LIMITE_DE_USO
    assert len(llm.de("pequeno")) == 2  # el tercero no llegó al modelo
    c = o.contacto("593991111111")
    db.refresh(c)
    assert c.modo == "humano" and "Límite mensual" in c.traspaso_motivo


def test_sin_limite_configurado_no_se_corta(operar, db):
    o = operar(ModeloFalso(pequeno=[clasif("otro")] * 3, tokens=(10_000_000, 0)), privacidad=False)
    assert all(o.enviar("hola", wamid=str(i)) for i in range(3))


# ---------- Aviso de privacidad ----------

def test_el_primer_mensaje_lleva_el_aviso_y_los_siguientes_no(operar, db):
    t = db.get(Tenant, tenant_id())
    t.politica_privacidad_url = "https://isp.example/privacidad"
    db.commit()
    o = operar(ModeloFalso(pequeno=[clasif("otro")] * 2))
    primera = o.enviar("hola", wamid="a")
    assert len(primera) == 2 and primera[0].startswith("Hola 👋 Soy el asistente virtual de Fuyu")
    assert "https://isp.example/privacidad" in primera[0] and "borremos" in primera[0]
    assert "inteligencia artificial" in primera[0] and "otros países" in primera[0]
    assert "audios e imágenes de comprobantes" in primera[0]  # lo que se procesa, dicho explícitamente
    assert len(o.enviar("gracias", wamid="b")) == 1
    db.refresh(o.contacto())
    assert o.contacto().aviso_privacidad_en == AHORA


def test_el_aviso_va_primero_aunque_el_mensaje_pase_a_una_persona(operar):
    [aviso, respuesta] = operar(ModeloFalso()).enviar("quiero hablar con una persona")
    assert aviso.startswith("Hola 👋") and "persona de nuestro equipo" in respuesta


def test_sin_politica_publicada_el_aviso_no_inventa_un_enlace(operar):
    aviso = operar(ModeloFalso(pequeno=[clasif("otro")])).enviar("hola")[0]
    assert "http" not in aviso and "solicítela por este chat" in aviso
    assert "inteligencia artificial" in aviso  # la información sobre terceros no depende de que haya enlace


# ---------- Derechos del titular ----------

@pytest.fixture
def con_datos(operar, db):
    o = operar(ModeloFalso(pequeno=[clasif("deuda")], grande=[llama("consultar_estado_cuenta"), dice("Debe $70.")]),
               privacidad=False)
    o.verificar()
    o.enviar("cuánto debo?")
    c = o.contacto()
    db.add(Comprobante(tenant_id=tenant_id(), contacto_id=c.id, hash_imagen="0" * 16, imagen=b"IMG", extraido={"banco": "X"},
                       estado="registrado", expira=AHORA))
    db.commit()
    return c


def test_acceso_devuelve_todo_lo_guardado(client, con_datos):
    r = client.get(f"/contactos/{con_datos.id}/datos").json()
    assert r["contacto"]["telefono"] == MARIA
    assert r["comprobantes"] == [{"id": r["comprobantes"][0]["id"], "estado": "registrado", "datos_leidos": {"banco": "X"},
                                  "creado": r["comprobantes"][0]["creado"], "imagen_guardada": True}]
    assert "riesgo" not in r["comprobantes"][0]
    # Quién dijo ser y cuándo se verificó también es dato personal de quien escribió: se entrega, sin el id del cliente del ERP.
    [v] = r["verificaciones"]
    assert v["relacion"] == "hijo" and v["nombre_declarado"] == "Diego" and v["verificacion_basica"] and "cliente_id" not in v


def test_supresion_borra_a_la_persona_y_vacia_la_auditoria(client, con_datos, db):
    cid = con_datos.id
    db.add(Mensaje(tenant_id=tenant_id(), contacto_id=cid, direccion="entrante", tipo="text", texto="mi cédula es 1802345678"))
    db.commit()
    assert db.scalars(select(LlamadaHerramienta)).all() and db.scalars(select(Mensaje)).all()
    assert client.delete(f"/contactos/{cid}").status_code == 204
    db.expire_all()
    assert db.get(Contacto, cid) is None
    assert db.scalars(select(Mensaje)).all() == [] and db.scalars(select(Comprobante)).all() == []
    assert db.scalars(select(Verificacion)).all() == []  # también lo que dijo ser y cuándo se verificó
    for fila in db.scalars(select(LlamadaHerramienta)):  # el rastro queda, sin datos personales
        assert fila.argumentos == {} and fila.detalle is None and fila.contacto_id is None
    assert client.get(f"/contactos/{cid}/datos").status_code == 404


def test_un_isp_no_accede_ni_borra_contactos_de_otro(client, con_datos, client_superadmin):
    b = client_superadmin.post("/admin/tenants", json={"slug": "isp-b", "nombre": "ISP B", "agentes": ["ventas"]}).json()
    clave = client_superadmin.post(f"/admin/tenants/{b['id']}/claves", json={"nombre": "ERP"}).json()["clave"]
    ajeno = {"X-API-Key": clave}
    assert client.get(f"/contactos/{con_datos.id}/datos", headers=ajeno).status_code == 404
    assert client.delete(f"/contactos/{con_datos.id}", headers=ajeno).status_code == 404


# ---------- Aviso del traspaso al personal ----------

def test_el_traspaso_avisa_al_webhook_del_isp_con_firma(db, monkeypatch):
    import hashlib
    import hmac
    import httpx

    from fuyu.nucleo.secretos import cifrar

    t = db.get(Tenant, tenant_id())
    t.traspaso_webhook_url = "https://erp.example/hooks/traspaso"
    t.erp_webhook_secreto_cifrado = cifrar("secreto-compartido-con-el-erp")
    c = Contacto(tenant_id=t.id, telefono=MARIA, nombre="María")
    db.add(c)
    db.commit()
    vistos = []
    http = httpx.Client(transport=httpx.MockTransport(lambda r: (vistos.append(r), httpx.Response(200))[1]))
    assert avisos.notificar_traspaso(t, c, "Cliente molesto", http=http) is True
    [req] = vistos
    esperado = hmac.new(b"secreto-compartido-con-el-erp", req.content, hashlib.sha256).hexdigest()
    assert req.headers["X-Fuyu-Signature"] == f"sha256={esperado}"
    assert b"Cliente molesto" in req.content and MARIA.encode() in req.content


def test_un_webhook_caido_no_rompe_el_traspaso(db):
    import httpx

    t = db.get(Tenant, tenant_id())
    t.traspaso_webhook_url = "https://erp.example/hooks/traspaso"
    c = Contacto(tenant_id=t.id, telefono=MARIA)
    db.add(c)
    db.commit()
    caido = httpx.Client(transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("sin red"))))
    assert avisos.notificar_traspaso(t, c, "x", http=caido) is False
    t.traspaso_webhook_url = None
    assert avisos.notificar_traspaso(t, c, "x") is False
