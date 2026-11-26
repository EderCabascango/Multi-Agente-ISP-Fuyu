"""Notas de voz: se transcriben y desde ahí son un mensaje de texto más."""

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from fuyu.canales.whatsapp.mensajes import MensajeEntrante, extraer_mensajes
from fuyu.canales.whatsapp.modelos import Mensaje
from fuyu.nucleo.config import get_settings
from fuyu.nucleo.modelos import Contacto
from fuyu.orquestador.llm import ModeloOpenAI
from fuyu.orquestador.orquestador import AUDIO_LARGO, AUDIO_NO_DESCARGADO, AUDIO_NO_ENTENDIDO
from tests.agentes.pagos.conftest import AHORA, MARIA, chat, wa  # noqa: F401  (fixtures)
from tests.conftest import tenant_id
from tests.orquestador.conftest import erp_mock, isp_completo  # noqa: F401
from tests.orquestador.fake import ModeloFalso, clasif, dice, llama


def audio_msg(media_id="a1", wamid="wamid-a1") -> MensajeEntrante:
    return MensajeEntrante(message_id=wamid, telefono=MARIA, tipo="audio", texto=None, media_id=media_id, recibido=AHORA)


@pytest.fixture
def audios(wa):  # noqa: F811
    wa.medios["a1"] = (b"OggS" + b"\0" * 5000, "audio/ogg; codecs=opus")
    return wa


def test_el_webhook_extrae_el_id_del_audio():
    payload = {"entry": [{"changes": [{"field": "messages", "value": {"metadata": {"phone_number_id": "1"}, "messages": [
        {"id": "w", "from": "593982892471", "timestamp": "1731326400", "type": "audio",
         "audio": {"id": "AUD-1", "mime_type": "audio/ogg; codecs=opus", "voice": True}}]}}]}]}
    [m] = extraer_mensajes(payload)
    assert (m.tipo, m.media_id, m.texto) == ("audio", "AUD-1", None)


def test_una_nota_de_voz_se_atiende_como_texto(chat, audios, db):  # noqa: F811
    llm = ModeloFalso(pequeno=[clasif("deuda")],
                      grande=[llama("consultar_estado_cuenta"), dice("Su deuda es de $70.00, mi estimado/a.")],
                      transcripciones=["buenas tardes, cuánto debo?"])
    c = chat(llm)
    assert c.enviar(audio_msg()) == ["Su deuda es de $70.00, mi estimado/a."]
    assert llm.audios == [(5004, "audio/ogg; codecs=opus")]
    assert llm.de("pequeno")[0]["mensajes"][-1] == {"role": "user", "content": "buenas tardes, cuánto debo?"}


def test_la_transcripcion_queda_en_el_historial_y_el_audio_no_se_guarda(client, audios, db, isp_completo, erp_mock):  # noqa: F811
    """Por el camino real (procesador): el mensaje guardado lleva el texto transcrito, no el audio."""
    from fuyu.canales.whatsapp.procesador import procesar_mensaje
    from fuyu.nucleo.modelos import Tenant
    from fuyu.orquestador import Orquestador

    llm = ModeloFalso(pequeno=[clasif("otro")], transcripciones=["hola, buenas"])
    orq = Orquestador(llm, fabrica_erp=lambda _t: erp_mock, settings=get_settings(), fabrica_whatsapp=lambda _t: audios)
    procesar_mensaje(db, db.get(Tenant, tenant_id()), audio_msg(), orq, audios)
    db.expire_all()
    m = db.scalars(select(Mensaje).where(Mensaje.wa_message_id == "wamid-a1")).one()
    assert m.texto == "hola, buenas" and m.datos == {"transcrito": True} and m.procesado is True
    assert "audio" not in {c.name for c in Mensaje.__table__.columns}  # no hay dónde guardar el sonido


def test_audio_demasiado_largo_pide_resumir(chat, audios):  # noqa: F811
    audios.medios["a1"] = (b"x" * (get_settings().audio_max_bytes + 1), "audio/ogg")
    llm = ModeloFalso()
    assert chat(llm).enviar(audio_msg()) == [AUDIO_LARGO] and llm.audios == []


def test_audio_que_no_se_descarga(chat, audios):  # noqa: F811
    llm = ModeloFalso()
    assert chat(llm).enviar(audio_msg("no-existe")) == [AUDIO_NO_DESCARGADO]


def test_transcripcion_vacia_pide_escribir(chat, audios):  # noqa: F811
    assert chat(ModeloFalso(transcripciones=["  "])).enviar(audio_msg()) == [AUDIO_NO_ENTENDIDO]


def test_si_el_proveedor_de_voz_falla_queda_para_revision(chat, audios, db):  # noqa: F811
    [r] = chat(ModeloFalso(transcripciones=[RuntimeError("OpenAI caído")])).enviar(audio_msg())
    assert "inconveniente técnico" in r
    db.expire_all()
    c = db.scalars(select(Contacto).where(Contacto.telefono == MARIA)).one()
    assert c.modo == "bot" and c.traspaso_en is not None


def test_lo_que_dice_la_voz_pasa_por_las_mismas_reglas_que_el_texto(chat, audios):  # noqa: F811
    llm = ModeloFalso(transcripciones=["quiero hablar con una persona"])
    [r] = chat(llm).enviar(audio_msg())
    assert "persona de nuestro equipo" in r and llm.llamadas == []


def test_modelo_openai_transcribe_con_el_tipo_base_del_audio():
    pedidos = []

    class Transcripciones:
        def create(self, **kw):
            pedidos.append(kw)
            return SimpleNamespace(text="hola")

    m = ModeloOpenAI(get_settings().model_copy(update={"openai_api_key": "x"}), trazar=False)
    m._cliente.audio = SimpleNamespace(transcriptions=Transcripciones())
    assert m.transcribir(b"datos", "audio/ogg; codecs=opus") == "hola"
    assert pedidos[0]["file"] == ("audio.ogg", b"datos", "audio/ogg")
    assert pedidos[0]["model"] == get_settings().llm_modelo_transcripcion and pedidos[0]["language"] == "es"
