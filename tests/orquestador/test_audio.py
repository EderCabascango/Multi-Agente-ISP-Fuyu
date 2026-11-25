"""Normalización de notas de voz con ffmpeg (simulado aquí; la conversión real se prueba en la imagen Docker)."""

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from fuyu.orquestador import audio
from fuyu.orquestador.orquestador import AUDIO_FORMATO
from tests.agentes.pagos.conftest import AHORA, MARIA, chat, wa  # noqa: F401  (fixtures)
from tests.orquestador.conftest import erp_mock, isp_completo  # noqa: F401
from tests.orquestador.fake import ModeloFalso, clasif
from tests.orquestador.test_voz import audio_msg


@pytest.fixture
def con_ffmpeg(monkeypatch):
    """ffmpeg 'instalado': registra cómo se lo invocó y devuelve un WAV falso."""
    llamadas = []

    def falso(cmd, input, capture_output, timeout, check):
        llamadas.append({"cmd": cmd, "input": input, "timeout": timeout})
        Path(cmd[-1]).write_bytes(b"RIFF....WAVEfmt ")  # ffmpeg escribe el WAV en el archivo de salida que se le indica
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(audio, "_which", lambda nombre: "/usr/bin/ffmpeg")
    monkeypatch.setattr(subprocess, "run", falso)
    return llamadas


@pytest.mark.parametrize("mime", ["audio/amr", "audio/aac", "audio/3gpp", "audio/ogg; codecs=opus", "audio/mp4", "audio/webm"])
def test_con_ffmpeg_todo_lo_que_no_es_wav_ni_mp3_se_convierte_a_wav(con_ffmpeg, mime):
    contenido, nuevo_mime = audio.normalizar(b"datos", mime)
    assert (contenido, nuevo_mime) == (b"RIFF....WAVEfmt ", "audio/wav")
    assert con_ffmpeg[0]["input"] == b"datos"


@pytest.mark.parametrize("mime", ["audio/wav", "audio/mpeg", "audio/mp3", "audio/x-wav"])
def test_wav_y_mp3_no_se_tocan(con_ffmpeg, mime):
    assert audio.normalizar(b"datos", mime) == (b"datos", mime)
    assert con_ffmpeg == []


def test_ffmpeg_se_invoca_sin_red_ni_archivos_locales_y_con_topes(con_ffmpeg):
    audio.normalizar(b"x", "audio/amr")
    cmd = con_ffmpeg[0]["cmd"]
    assert cmd[0] == "ffmpeg" and "-nostdin" in cmd
    assert cmd[cmd.index("-protocol_whitelist") + 1] == "pipe"  # un «audio» que sea una lista de reproducción no lee nada local
    assert cmd[cmd.index("-i") + 1] == "pipe:0"  # la entrada solo por stdin: nunca una ruta del servidor
    assert cmd[-1].endswith("salida.wav") and "fuyu-audio-" in cmd[-1]  # salida en una carpeta temporal propia
    assert cmd[cmd.index("-t") + 1] == str(audio.MAX_SEGUNDOS) and cmd[cmd.index("-ar") + 1] == "16000"
    assert con_ffmpeg[0]["timeout"] == audio.TIMEOUT_S


def test_sin_ffmpeg_pasa_lo_que_el_proveedor_acepta_y_rechaza_el_resto():
    assert audio.normalizar(b"x", "audio/ogg; codecs=opus") == (b"x", "audio/ogg; codecs=opus")
    for mime in ("audio/amr", "audio/aac", "audio/3gpp", ""):
        with pytest.raises(audio.AudioNoSoportado):
            audio.normalizar(b"x", mime)


def test_fallas_de_ffmpeg_son_errores_controlados(monkeypatch):
    monkeypatch.setattr(audio, "_which", lambda n: "/usr/bin/ffmpeg")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stdout=b"", stderr=b"corrupto"))
    with pytest.raises(audio.AudioNoSoportado):
        audio.normalizar(b"x", "audio/amr")

    def lento(*a, **k):
        raise subprocess.TimeoutExpired("ffmpeg", 30)

    monkeypatch.setattr(subprocess, "run", lento)
    with pytest.raises(audio.AudioNoSoportado):
        audio.normalizar(b"x", "audio/amr")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=b"", stderr=b""))
    with pytest.raises(audio.AudioNoSoportado):  # ffmpeg dice que fue bien pero no escribió nada
        audio.normalizar(b"x", "audio/amr")


def test_la_nota_de_voz_llega_a_whisper_ya_convertida(chat, wa, con_ffmpeg):  # noqa: F811
    wa.medios["amr"] = (b"#!AMR\n" + b"\0" * 3000, "audio/amr")
    llm = ModeloFalso(pequeno=[clasif("otro")], transcripciones=["hola, buenas"])
    chat(llm).enviar(audio_msg("amr"))
    assert llm.audios == [(len(b"RIFF....WAVEfmt "), "audio/wav")]  # lo que se transcribe es el WAV, no el AMR


def test_un_formato_imposible_pide_escribir_en_vez_de_fallar(chat, wa):  # noqa: F811
    wa.medios["amr"] = (b"#!AMR\n" + b"\0" * 3000, "audio/amr")  # sin ffmpeg en el entorno de prueba
    llm = ModeloFalso()
    assert chat(llm).enviar(audio_msg("amr")) == [AUDIO_FORMATO] and llm.audios == []


def test_la_carpeta_temporal_se_borra_siempre(con_ffmpeg, monkeypatch):
    carpetas = []
    original = audio.tempfile.TemporaryDirectory

    class Registrada(original):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            carpetas.append(Path(self.name))

    monkeypatch.setattr(audio.tempfile, "TemporaryDirectory", Registrada)
    audio.normalizar(b"x", "audio/amr")
    assert carpetas and not carpetas[0].exists()
