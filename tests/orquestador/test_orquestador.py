"""Orquestador de punta a punta con un modelo falso: router, agentes con herramientas, traspaso a humano."""

import pytest
from sqlalchemy import select

from fuyu.gateway.modelos import LlamadaHerramienta
from fuyu.nucleo.modelos import Contacto
from fuyu.orquestador import traspaso
from fuyu.orquestador.intencion import reglas_de_traspaso
from tests.conftest import tenant_id
from tests.orquestador.conftest import MARIA, simular
from tests.orquestador.fake import clasif, dice, llama


def contacto(db, telefono=MARIA) -> Contacto:
    db.expire_all()
    return db.scalars(select(Contacto).where(Contacto.tenant_id == tenant_id(), Contacto.telefono == telefono)).one()


# ---------- Reglas de traspaso (sin modelo) ----------

@pytest.mark.parametrize("texto", [
    "quiero hablar con una persona", "Pásame con un asesor por favor", "necesito un humano", "Quiero hablar con el supervisor",
    "voy a poner una denuncia en la Arcotel", "Mi abogado los va a demandar"])
def test_reglas_detectan_humano_y_tema_legal(texto):
    assert reglas_de_traspaso(texto)


@pytest.mark.parametrize("texto", ["hola buenas", "cuánto debo?", "no tengo internet", "quiero contratar el plan de 100"])
def test_reglas_no_se_disparan_en_mensajes_normales(texto):
    assert reglas_de_traspaso(texto) is None


def test_pedir_una_persona_pasa_a_humano_sin_llamar_al_modelo(client, bot, db):
    llm = bot()
    r = simular(client, "quiero hablar con una persona")
    assert len(r) == 1 and "persona de nuestro equipo" in r[0]
    assert llm.llamadas == []
    c = contacto(db)
    assert c.modo == "humano" and "pidió hablar" in c.traspaso_motivo and c.traspaso_en is not None


def test_en_modo_humano_el_bot_calla_hasta_liberar(client, bot, db):
    llm = bot(pequeno=[clasif("otro")])
    simular(client, "necesito un asesor")
    assert simular(client, "hola?") == []  # silencio: lo atiende una persona
    assert llm.llamadas == []

    c = contacto(db)
    assert client.post(f"/conversaciones/{c.id}/liberar").json()["modo"] == "bot"
    assert "asistente virtual" in simular(client, "hola")[0]


# ---------- Router ----------

def test_saludo_responde_sin_modelo_grande(client, bot):
    llm = bot(pequeno=[clasif("otro")])
    [r] = simular(client, "hola buenas")
    assert "asistente virtual" in r and "internet" in r and "planes" in r
    assert llm.de("grande") == []


def test_baja_confianza_pasa_a_humano(client, bot, db):
    bot(pequeno=[clasif("soporte", confianza=0.3, motivo="ambiguo")])
    [r] = simular(client, "eh...")
    assert "persona" in r
    assert "Baja confianza" in contacto(db).traspaso_motivo


def test_enojo_pasa_a_humano_con_disculpa(client, bot, db):
    bot(pequeno=[clasif("soporte", enojo=True, motivo="insultos")])
    [r] = simular(client, "ya me tienen harto con su servicio")
    assert "Lamento" in r and contacto(db).modo == "humano"


def test_clasificacion_invalida_pasa_a_humano(client, bot, db):
    from fuyu.orquestador.llm import RespuestaLLM
    bot(pequeno=[RespuestaLLM(texto="no es json")])
    simular(client, "hola")
    assert contacto(db).modo == "humano"


def test_modulo_no_contratado_pasa_a_humano(client, bot, db, isp_completo):
    isp_completo.agentes = ["ventas"]
    db.commit()
    llm = bot(pequeno=[clasif("soporte")])
    simular(client, "no tengo internet")
    assert llm.de("grande") == []
    assert "no tiene ese módulo" in contacto(db).traspaso_motivo


# ---------- Agentes con herramientas ----------

def test_deuda_consulta_el_erp_y_responde_con_sus_datos(client, bot, db):
    llm = bot(
        pequeno=[clasif("deuda")],
        grande=[llama("consultar_estado_cuenta"), dice("Su deuda es de $35.00, mi estimado/a.")],
    )
    [r] = simular(client, "cuánto debo?")
    assert r == "Su deuda es de $35.00, mi estimado/a."

    primera = llm.de("grande")[0]
    sistema = primera["mensajes"][0]["content"]
    assert "María Pérez" in sistema  # identificada por su teléfono antes de que el modelo actúe
    assert "SOLO con lo que devuelvan las herramientas" in sistema
    nombres = {t["function"]["name"] for t in primera["herramientas"]}
    assert "pasar_a_humano" in nombres and "consultar_estado_cuenta" in nombres
    assert "crear_ticket" not in nombres and "listar_planes" not in nombres  # mínimo privilegio

    segunda = llm.de("grande")[1]["mensajes"]
    resultado = segunda[-1]
    assert resultado["role"] == "tool" and resultado["tool_call_id"] == "call-1" and "deuda_total" in resultado["content"]
    assert contacto(db).agente_activo == "pagos"


def test_las_llamadas_a_herramientas_quedan_auditadas(client, bot, db):
    bot(pequeno=[clasif("deuda")], grande=[llama("consultar_estado_cuenta"), dice("ok")])
    simular(client, "cuánto debo?")
    filas = db.scalars(select(LlamadaHerramienta).order_by(LlamadaHerramienta.id)).all()
    assert [(f.agente, f.herramienta, f.resultado) for f in filas] == [
        ("pagos", "identificar_cliente", "ok"), ("pagos", "consultar_estado_cuenta", "ok")]
    assert filas[0].conversacion.startswith("fuyu-")


def test_el_modelo_no_puede_consultar_a_otro_cliente(client, bot):
    llm = bot(pequeno=[clasif("deuda")],
              grande=[llama("consultar_estado_cuenta", {"cliente_id": 4}), dice("No pude consultarlo.")])
    simular(client, "cuánto debe Carlos Toapanta?")
    rechazo = llm.de("grande")[1]["mensajes"][-1]["content"]
    assert "argumentos_invalidos" in rechazo and "cliente_id" in rechazo


def test_numero_no_registrado_no_se_identifica(client, bot):
    llm = bot(pequeno=[clasif("deuda")], grande=[dice("Le paso con una persona.")])
    simular(client, "cuánto debo?", telefono="593987654300")
    assert "NO corresponde a un cliente registrado" in llm.de("grande")[0]["mensajes"][0]["content"]


def test_soporte_crea_ticket(client, bot, erp_mock):
    bot(pequeno=[clasif("soporte")],
        grande=[llama("crear_ticket", {"categoria": "sin_servicio", "resumen": "Sin internet, ya reinició el equipo"}),
                dice("Listo, su ticket quedó registrado.")])
    assert simular(client, "sigo sin internet") == ["Listo, su ticket quedó registrado."]
    assert erp_mock.ver_ticket(1).cliente_id == 1


def test_el_modelo_pide_pasar_a_humano(client, bot, db):
    bot(pequeno=[clasif("ventas")],
        grande=[llama("pasar_a_humano", {"motivo": "Pide descuento especial"})])
    [r] = simular(client, "me hacen descuento si contrato tres líneas?")
    assert "persona de nuestro equipo" in r
    assert contacto(db).traspaso_motivo == "Pide descuento especial"


def test_agente_que_agota_los_pasos_pasa_a_humano(client, bot, db):
    from fuyu.nucleo.config import get_settings
    pasos = get_settings().llm_max_pasos
    bot(pequeno=[clasif("soporte")], grande=[llama("consultar_servicio", id=f"c{i}") for i in range(pasos)])
    simular(client, "no funciona")
    assert "máximo de pasos" in contacto(db).traspaso_motivo


def test_continuar_la_conversacion_mantiene_el_agente(client, bot, db):
    llm = bot(pequeno=[clasif("deuda"), clasif("otro")],
              grande=[dice("¿Desea ver su deuda?"), dice("Con gusto, hasta luego.")])
    simular(client, "hola, mi deuda")
    simular(client, "gracias")
    assert "pagos" in llm.de("pequeno")[1]["mensajes"][0]["content"]  # el clasificador sabe el agente activo
    assert contacto(db).agente_activo == "pagos"
    assert len(llm.de("grande")) == 2


def test_el_historial_llega_al_modelo(client, bot):
    llm = bot(pequeno=[clasif("deuda"), clasif("deuda")], grande=[dice("Debe $35."), dice("Vence el 5.")])
    simular(client, "cuánto debo?")
    simular(client, "y cuándo vence?")
    roles = [(m["role"], m["content"]) for m in llm.de("grande")[1]["mensajes"][1:]]
    assert roles == [("user", "cuánto debo?"), ("assistant", "Debe $35."), ("user", "y cuándo vence?")]


# ---------- Robustez ----------

def test_si_el_modelo_falla_el_cliente_no_queda_en_silencio(client, bot, db):
    llm = bot(pequeno=[])  # el falso lanza AssertionError al primer uso: simula una caída del proveedor
    [r] = simular(client, "hola")
    assert "inconveniente técnico" in r
    assert contacto(db).modo == "humano" and "Error técnico" in contacto(db).traspaso_motivo


def test_mensaje_que_no_es_texto_pide_escribirlo(client, bot, db):
    from fuyu.agentes.base import SOLO_TEXTO
    from fuyu.canales.whatsapp.mensajes import MensajeEntrante
    from fuyu.nucleo.modelos import Tenant
    from fuyu.orquestador import Orquestador
    from fuyu.nucleo.config import get_settings
    from tests.orquestador.fake import ModeloFalso
    from datetime import datetime, timezone

    orq = Orquestador(ModeloFalso(), settings=get_settings())
    c = Contacto(tenant_id=tenant_id(), telefono=MARIA)
    db.add(c)
    db.commit()
    m = MensajeEntrante(message_id="x", telefono=MARIA, tipo="image", texto=None, recibido=datetime.now(timezone.utc))
    [r] = orq.responder(db, db.get(Tenant, tenant_id()), c, m)
    assert r.texto == SOLO_TEXTO


# ---------- Bandeja ----------

def test_bandeja_de_conversaciones_y_aislamiento(client, bot, db, client_superadmin):
    bot()
    simular(client, "quiero un asesor", telefono=MARIA)
    simular(client, "pásame con una persona", telefono="593991111111")
    b = client.get("/conversaciones/humano").json()
    assert [x["telefono"] for x in b] == [MARIA, "593991111111"] and b[0]["motivo"]

    # Otro ISP no ve ni toca esas conversaciones
    t = client_superadmin.post("/admin/tenants", json={"slug": "isp-b", "nombre": "ISP B", "agentes": ["ventas"]}).json()
    clave = client_superadmin.post(f"/admin/tenants/{t['id']}/claves", json={"nombre": "ERP"}).json()["clave"]
    ajeno = {"X-API-Key": clave}
    assert client.get("/conversaciones/humano", headers=ajeno).json() == []
    assert client.post(f"/conversaciones/{b[0]['contacto_id']}/liberar", headers=ajeno).status_code == 404

    client.post(f"/conversaciones/{b[0]['contacto_id']}/liberar")
    assert [x["telefono"] for x in client.get("/conversaciones/humano").json()] == ["593991111111"]


def test_tomar_manualmente_silencia_al_bot(client, bot, db):
    llm = bot(pequeno=[clasif("otro")])
    simular(client, "hola")
    c = contacto(db)
    assert client.post(f"/conversaciones/{c.id}/tomar").json()["modo"] == "humano"
    assert simular(client, "hola otra vez") == []
    assert len(llm.llamadas) == 1
