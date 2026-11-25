"""La lógica del script de smoke test (se prueba con un proveedor falso; el script real solo se corre a mano en staging)."""

import importlib.util
import json
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from fuyu.nucleo.config import get_settings
from fuyu.orquestador import trazas
from fuyu.orquestador.llm import RespuestaLLM
from tests.agentes.pagos.conftest import imagen_de, lectura
from tests.orquestador.fake import ModeloFalso, clasif, dice, llama

RAIZ = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("smoke_proveedores", RAIZ / "scripts" / "smoke_proveedores.py")
smoke = importlib.util.module_from_spec(spec)
sys.modules["smoke_proveedores"] = smoke
spec.loader.exec_module(smoke)

AJUSTES = get_settings().model_copy(update={"openai_api_key": "sk-prueba", "langfuse_public_key": "pk", "langfuse_secret_key": "sk"})


class Proveedor(ModeloFalso):
    """Modelo falso con embeddings controlables (la bolsa de palabras no relaciona «lento» con «lenta»)."""

    def __init__(self, *a, embeddings=None, **k):
        super().__init__(*a, **k)
        self._emb = embeddings

    def embeber(self, textos):
        return self._emb(textos) if self._emb else super().embeber(textos)


def vec(*coords, dim=1536):
    return [*coords] + [0.0] * (dim - len(coords))


def embeddings_con_sentido(textos):
    return [{"internet lento": vec(1, 0.1), "conexión lenta": vec(0.9, 0.2), "receta de ceviche de camarón": vec(0, 1)}[t] for t in textos]


def chat_ok(**k):
    return Proveedor(pequeno=[clasif("soporte")], grande=[llama("consultar_servicio"), dice("Su servicio está activo.")], **k)


# ---------- 1. Chat y router ----------

def test_chat_ok():
    detalle = smoke.paso_chat(chat_ok(tokens=(10, 5)), AJUSTES)
    assert "router→soporte" in detalle and "herramienta llamada" in detalle and "Su servicio está activo" in detalle


def test_chat_falla_si_el_router_no_devuelve_json():
    llm = Proveedor(pequeno=[RespuestaLLM(texto="Claro, es soporte")], grande=[])
    with pytest.raises(AssertionError, match="no devolvió el JSON esperado"):
        smoke.paso_chat(llm, AJUSTES)


def test_chat_falla_si_clasifica_mal_un_caso_obvio():
    llm = Proveedor(pequeno=[clasif("ventas")], grande=[])
    with pytest.raises(AssertionError, match="esperado: soporte"):
        smoke.paso_chat(llm, AJUSTES)


def test_chat_falla_si_el_modelo_grande_ignora_la_herramienta():
    llm = Proveedor(pequeno=[clasif("soporte")], grande=[dice("Su servicio está bien, no se preocupe.")])
    with pytest.raises(AssertionError, match="no llamó a la herramienta"):
        smoke.paso_chat(llm, AJUSTES)


def test_chat_falla_si_no_responde_tras_el_resultado_de_la_herramienta():
    llm = Proveedor(pequeno=[clasif("soporte")], grande=[llama("consultar_servicio"), RespuestaLLM(texto="")])
    with pytest.raises(AssertionError, match="no produjo respuesta"):
        smoke.paso_chat(llm, AJUSTES)


# ---------- 2. Embeddings ----------

def test_embeddings_ok_compara_con_la_columna_real_de_pgvector():
    detalle = smoke.paso_embeddings(Proveedor(embeddings=embeddings_con_sentido), AJUSTES)
    assert "1536 dimensiones" in detalle and "columna en la base: vector(1536)" in detalle


def test_embeddings_falla_con_otra_dimension():
    llm = Proveedor(embeddings=lambda t: [vec(1, dim=3072) for _ in t])
    with pytest.raises(AssertionError, match=r"3072 dimensiones.*vector\(1536\)"):
        smoke.paso_embeddings(llm, AJUSTES)


def test_embeddings_falla_si_no_distinguen_significado():
    llm = Proveedor(embeddings=lambda t: [vec(1, 0), vec(0, 1), vec(1, 0.01)])
    with pytest.raises(AssertionError, match="no distinguen significado"):
        smoke.paso_embeddings(llm, AJUSTES)


def test_embeddings_falla_si_la_base_tiene_otra_dimension(monkeypatch):
    from sqlalchemy import text
    from fuyu.nucleo.db import get_engine

    with get_engine().begin() as cn:
        cn.execute(text("ALTER TABLE fragmentos ALTER COLUMN embedding TYPE vector(768)"))
    try:
        with pytest.raises(AssertionError, match=r"vector\(768\)"):
            smoke.paso_embeddings(Proveedor(embeddings=embeddings_con_sentido), AJUSTES)
    finally:
        with get_engine().begin() as cn:
            cn.execute(text("ALTER TABLE fragmentos ALTER COLUMN embedding TYPE vector(1536)"))


# ---------- 3. Whisper ----------

def test_whisper_se_omite_sin_audio():
    with pytest.raises(smoke.Omitido, match="--audio"):
        smoke.paso_whisper(Proveedor(), AJUSTES, None)


def test_whisper_ok(tmp_path):
    f = tmp_path / "nota.ogg"
    f.write_bytes(b"OggS" + b"\0" * 2000)
    llm = Proveedor(transcripciones=["hola, quiero saber mi deuda"])
    detalle = smoke.paso_whisper(llm, AJUSTES, str(f))
    assert "hola, quiero saber mi deuda" in detalle and "ffmpeg no instalado" in detalle
    assert llm.audios == [(2004, "audio/ogg")]


@pytest.mark.parametrize("nombre,transcripcion,error", [
    ("nota.xyz", "x", "desconocida"), ("nota.ogg", "  ", "vacía")])
def test_whisper_falla(tmp_path, nombre, transcripcion, error):
    f = tmp_path / nombre
    f.write_bytes(b"datos")
    with pytest.raises(AssertionError, match=error):
        smoke.paso_whisper(Proveedor(transcripciones=[transcripcion]), AJUSTES, str(f))


# ---------- 4. Visión ----------

def test_vision_se_omite_sin_imagen():
    with pytest.raises(smoke.Omitido, match="--imagen"):
        smoke.paso_vision(Proveedor(), AJUSTES, None)


def imagen(tmp_path):
    f = tmp_path / "comprobante.jpg"
    f.write_bytes(imagen_de(1))
    return str(f)


def test_vision_ok(tmp_path):
    d = smoke.paso_vision(Proveedor(grande=[RespuestaLLM(texto=lectura())]), AJUSTES, imagen(tmp_path))
    assert "TX-778899" in d and "Banco Pichincha" in d and "ATENCIÓN" not in d


def test_vision_avisa_de_lo_que_no_pudo_leer(tmp_path):
    d = smoke.paso_vision(Proveedor(grande=[RespuestaLLM(texto=lectura(nro_transaccion=None))]), AJUSTES, imagen(tmp_path))
    assert "ATENCIÓN" in d and "número de transacción" in d


@pytest.mark.parametrize("respuesta,error", [
    (lectura(es_comprobante=False), "NO es un comprobante"),
    (lectura(legible=False), "ilegible"),
    ("esto no es json", "JSON válido"),
])
def test_vision_falla(tmp_path, respuesta, error):
    with pytest.raises(AssertionError, match=error):
        smoke.paso_vision(Proveedor(grande=[RespuestaLLM(texto=respuesta)]), AJUSTES, imagen(tmp_path))


def test_vision_rechaza_un_archivo_que_no_es_imagen(tmp_path):
    f = tmp_path / "falso.jpg"
    f.write_bytes(b"%PDF-1.4")
    from fuyu.agentes.pagos.imagen import ImagenInvalida
    with pytest.raises(ImagenInvalida):
        smoke.paso_vision(Proveedor(), AJUSTES, str(f))


# ---------- 5. Langfuse ----------

class LangfuseFalso:
    def __init__(self, auth=True, visible=True):
        self.auth, self.visible, self.flushes, self.enviado = auth, visible, 0, []
        self.api = type("Api", (), {"trace": self})()

    def auth_check(self):
        return self.auth

    @contextmanager
    def start_as_current_observation(self, **kw):
        self.enviado.append(kw)
        yield type("Span", (), {"update": lambda s, **k: self.enviado.append(k)})()

    def get_current_trace_id(self):
        return "traza-123"

    def flush(self):
        self.flushes += 1

    def get(self, id_traza):  # api.trace.get
        if not self.visible:
            raise RuntimeError("404")
        return {"id": id_traza}

    def get_trace_url(self, trace_id=None):
        return f"https://langfuse.test/trace/{trace_id}"


@pytest.fixture
def langfuse(monkeypatch):
    def instalar(falso):
        trazas._cliente.cache_clear()
        monkeypatch.setattr(trazas, "_cliente", type("F", (), {"__call__": lambda s: falso, "cache_clear": lambda s: None})())
        monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
        return falso

    yield instalar
    trazas._cliente.cache_clear() if hasattr(trazas._cliente, "cache_clear") else None


def test_langfuse_ok(langfuse):
    falso = langfuse(LangfuseFalso())
    detalle = smoke.paso_langfuse(AJUSTES)
    assert "credenciales válidas" in detalle and "traza-123" in detalle and "visible en el servidor" in detalle
    assert "https://langfuse.test/trace/traza-123" in detalle
    assert falso.flushes == 1 and falso.enviado[0]["name"] == "mensaje-whatsapp"
    assert falso.enviado[0]["input"] == "smoke test de proveedores"


def test_langfuse_credenciales_rechazadas(langfuse):
    langfuse(LangfuseFalso(auth=False))
    with pytest.raises(AssertionError, match="rechazó las credenciales"):
        smoke.paso_langfuse(AJUSTES)


def test_langfuse_traza_que_tarda_en_aparecer_no_es_fallo(langfuse):
    langfuse(LangfuseFalso(visible=False))
    assert "aún no aparece" in smoke.paso_langfuse(AJUSTES)


def test_langfuse_sin_claves_es_un_fallo_claro():
    sin = get_settings().model_copy(update={"langfuse_public_key": "", "langfuse_secret_key": ""})
    with pytest.raises(AssertionError, match="LANGFUSE_PUBLIC_KEY"):
        smoke.paso_langfuse(sin)


# ---------- main: orquestación y códigos de salida ----------

@pytest.fixture
def todo_ok(monkeypatch):
    monkeypatch.setattr(smoke, "paso_chat", lambda *a: "chat ok")
    monkeypatch.setattr(smoke, "paso_embeddings", lambda *a: "emb ok")
    monkeypatch.setattr(smoke, "paso_whisper", lambda llm, s, ruta: "whisper ok" if ruta else (_ for _ in ()).throw(smoke.Omitido("falta --audio")))
    monkeypatch.setattr(smoke, "paso_vision", lambda llm, s, ruta: "vision ok" if ruta else (_ for _ in ()).throw(smoke.Omitido("falta --imagen")))
    monkeypatch.setattr(smoke, "paso_langfuse", lambda s: "langfuse ok")


def test_salida_0_si_todo_ok(todo_ok, capsys):
    assert smoke.main(["--audio", "a.ogg", "--imagen", "c.jpg"], llm=Proveedor(), settings=AJUSTES) == 0
    salida = capsys.readouterr().out
    assert "TODO OK" in salida and salida.count("[OK") == 5


def test_los_omitidos_no_fallan_salvo_con_estricto(todo_ok):
    assert smoke.main([], llm=Proveedor(), settings=AJUSTES) == 0
    assert smoke.main(["--estricto"], llm=Proveedor(), settings=AJUSTES) == 1


def test_salida_1_si_un_paso_falla_y_los_demas_igual_corren(monkeypatch, todo_ok, capsys):
    def roto(*a):
        raise RuntimeError("401 Unauthorized: clave inválida")

    monkeypatch.setattr(smoke, "paso_chat", roto)
    assert smoke.main(["--audio", "a", "--imagen", "b"], llm=Proveedor(), settings=AJUSTES) == 1
    salida = capsys.readouterr().out
    assert "[FALLO" in salida and "401 Unauthorized" in salida and "FALLARON: chat" in salida and "[OK" in salida


def test_omitir_pasos_pedidos(todo_ok, capsys):
    smoke.main(["--omitir", "chat", "langfuse", "--audio", "a", "--imagen", "b"], llm=Proveedor(), settings=AJUSTES)
    salida = capsys.readouterr().out
    assert "[OMITIDO ] chat" in salida and "pedido con --omitir" in salida


def test_json(todo_ok, capsys):
    smoke.main(["--json", "--audio", "a", "--imagen", "b"], llm=Proveedor(), settings=AJUSTES)
    datos = json.loads(capsys.readouterr().out)
    assert [d["paso"] for d in datos] == list(smoke.PASOS) and all(d["estado"] == "OK" for d in datos)


def test_salida_2_sin_configuracion(capsys):
    sin = get_settings().model_copy(update={"openai_api_key": ""})
    assert smoke.main([], settings=sin) == 2
    assert "OPENAI_API_KEY" in capsys.readouterr().err


def test_el_script_no_lo_recoge_pytest():
    import tomllib
    cfg = tomllib.loads((RAIZ / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["pytest"]["ini_options"]
    assert cfg["testpaths"] == ["tests"] and not (RAIZ / "scripts" / "test_smoke.py").exists()
    assert not Path(smoke.__file__).name.startswith("test_")
