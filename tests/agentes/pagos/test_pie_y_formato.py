"""El texto que llega tras la foto, y el formato de lo que escribe el modelo."""

from datetime import timedelta

from fuyu.canales.whatsapp.mensajes import formato_whatsapp
from fuyu.canales.whatsapp.modelos import Mensaje
from fuyu.nucleo.modelos import Contacto
from fuyu.orquestador.llm import RespuestaLLM
from tests.agentes.pagos.conftest import chat, cuentas, imagen_msg, lectura, texto_msg, wa  # noqa: F401  (fixtures)
from tests.conftest import AHORA, tenant_id
from tests.orquestador.conftest import erp_mock, isp_completo  # noqa: F401
from tests.orquestador.fake import ModeloFalso, clasif, dice


def foto():
    return imagen_msg().model_copy(update={"crudo": {"timestamp": str(int(AHORA.timestamp()))}})


def enviar_foto(c, db):
    """Como el canal: la foto queda en el historial antes de que el agente la atienda."""
    m = foto()
    salida = c.enviar(m)
    contacto = db.query(Contacto).filter_by(tenant_id=tenant_id(), telefono=m.telefono).one()
    db.add(Mensaje(tenant_id=tenant_id(), contacto_id=contacto.id, direccion="entrante", wa_message_id=m.message_id,
                   tipo="image", datos=m.crudo))
    db.commit()
    return salida


def texto(t: str, segundos: int, wamid: str):
    return texto_msg(t, wamid=wamid).model_copy(update={"recibido": AHORA + timedelta(seconds=segundos)})


def test_el_pie_escrito_tras_la_foto_no_genera_una_segunda_respuesta(chat, cuentas, db):
    llm = ModeloFalso(pequeno=[], grande=[RespuestaLLM(texto=lectura()), dice("¿Son correctos estos datos?")])
    c = chat(llm)
    assert enviar_foto(c, db) == ["¿Son correctos estos datos?"]
    assert c.enviar(texto("Pago de noviembre", 3, "w2")) == []


def test_lo_que_pide_respuesta_se_contesta_aunque_llegue_tras_la_foto(chat, cuentas, db):
    llm = ModeloFalso(pequeno=[clasif("pago")] * 3,
                      grande=[RespuestaLLM(texto=lectura()), dice("¿Son correctos?"), dice("a"), dice("b"), dice("c")])
    c = chat(llm)
    enviar_foto(c, db)
    assert c.enviar(texto("pago del mes, pero sigo sin internet", 3, "w2"))
    assert c.enviar(texto("¿ya quedó mi pago?", 5, "w3"))
    assert c.enviar(texto("pago del mes", 120, "w4"))  # ya pudo leer la respuesta: es un mensaje nuevo


def test_formato_de_whatsapp():
    assert formato_whatsapp("- Banco: **Banco Pichincha**\n## Datos\n[Política](https://x.ec/p)") == (
        "- Banco: *Banco Pichincha*\n*Datos*\nPolítica: https://x.ec/p")
    assert formato_whatsapp("Cuenta •••• 4909 y 2*3=6") == "Cuenta •••• 4909 y 2*3=6"
