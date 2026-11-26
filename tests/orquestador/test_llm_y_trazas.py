"""Capa del proveedor (sin red), trazas desactivadas y configuración obligatoria en prod."""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from fuyu.nucleo.config import Settings, get_settings
from fuyu.orquestador import trazas
from fuyu.orquestador.llm import ModeloOpenAI, _argumentos, a_formato_openai


def test_esquema_del_gateway_a_formato_openai():
    [t] = a_formato_openai([{"name": "x", "description": "d", "input_schema": {"type": "object", "properties": {}}}])
    assert t == {"type": "function", "function": {"name": "x", "description": "d",
                                                   "parameters": {"type": "object", "properties": {}}}}


def test_argumentos_invalidos_no_rompen_y_el_gateway_los_rechaza():
    assert _argumentos('{"a": 1}') == {"a": 1}
    assert _argumentos(None) == {}
    assert "_json_invalido" in _argumentos("{no es json")
    assert "_json_invalido" in _argumentos("[1, 2]")


def test_modelo_openai_traduce_la_respuesta(monkeypatch):
    llamada = SimpleNamespace(id="c1", function=SimpleNamespace(name="consultar_servicio", arguments="{}"))
    msg = SimpleNamespace(content=None, tool_calls=[llamada])
    pedidos = []

    def crear(**kw):
        pedidos.append(kw)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    m = ModeloOpenAI(get_settings().model_copy(update={"openai_api_key": "x"}), trazar=False)
    monkeypatch.setattr(m._cliente.chat.completions, "create", crear)
    r = m.completar(tamano="grande", mensajes=[{"role": "user", "content": "hola"}], herramientas=[{"type": "function"}],
                    json_estricto=True)
    assert [(h.id, h.nombre, h.argumentos) for h in r.herramientas] == [("c1", "consultar_servicio", {})]
    assert pedidos[0]["model"] == get_settings().llm_modelo_grande
    assert pedidos[0]["response_format"] == {"type": "json_object"} and pedidos[0]["tools"]
    assert r.como_mensaje()["tool_calls"][0]["function"]["name"] == "consultar_servicio"


def test_azure_se_usa_con_endpoint(monkeypatch):
    s = get_settings().model_copy(update={"openai_api_key": "x", "azure_openai_endpoint": "https://isp.openai.azure.com"})
    assert type(ModeloOpenAI(s, trazar=False)._cliente).__name__ == "AzureOpenAI"


def test_sin_claves_las_trazas_no_hacen_nada():
    assert not trazas.activas()
    with trazas.traza(tenant_slug="fuyu", contacto_id=1, conversacion="c", entrada="hola") as registrar:
        registrar({"ok": True})
    trazas.vaciar()


def test_prod_exige_llm_y_langfuse(monkeypatch):
    monkeypatch.setenv("ENTORNO", "prod")
    monkeypatch.setenv("CLAVE_SECRETOS", "x")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "")
    monkeypatch.setenv("REDIS_URL", "")
    with pytest.raises(ValidationError) as e:
        Settings()
    assert all(v in str(e.value) for v in ("OPENAI_API_KEY", "LANGFUSE_PUBLIC_KEY", "REDIS_URL"))


def test_embeddings_de_menos_dimensiones_se_rellenan_con_ceros_y_no_cambian_el_coseno():
    import math

    from fuyu.orquestador.llm import _ajustar_dimension
    a, b = [1.0, 2.0, 3.0], [3.0, 1.0, 0.5]
    def coseno(x, y):
        return sum(p * q for p, q in zip(x, y)) / (math.hypot(*x) * math.hypot(*y))
    pa, pb = _ajustar_dimension(a, 8), _ajustar_dimension(b, 8)
    assert len(pa) == 8 and pa[3:] == [0.0] * 5
    assert math.isclose(coseno(a, b), coseno(pa, pb))
    import pytest
    with pytest.raises(ValueError, match="migre"):
        _ajustar_dimension([0.1] * 9, 8)


def test_si_el_modelo_grande_esta_saturado_se_usa_el_de_respaldo_sin_esperar():
    from types import SimpleNamespace as N

    import httpx
    from openai import RateLimitError
    m = ModeloOpenAI(get_settings().model_copy(update={"openai_api_key": "x", "llm_modelo_respaldo": "chico"}), trazar=False)
    pedidos = []

    def crear(**args):
        pedidos.append(args["model"])
        if args["model"] != "chico":
            r = httpx.Response(429, request=httpx.Request("POST", "http://x"))
            raise RateLimitError("saturado", response=r, body=None)
        return N(choices=[N(message=N(content="ok", tool_calls=None))], usage=None)

    cliente = N(chat=N(completions=N(create=crear)))
    cliente.with_options = lambda **_: cliente
    m._cliente = cliente
    assert m.completar(tamano="grande", mensajes=[{"role": "user", "content": "hola"}]).texto == "ok"
    assert pedidos == [m._modelos["grande"], "chico"]


def test_una_llamada_a_herramienta_rechazada_por_el_proveedor_se_convierte_en_respuesta_de_texto():
    from types import SimpleNamespace as N

    import httpx
    from openai import BadRequestError
    m = ModeloOpenAI(get_settings().model_copy(update={"openai_api_key": "x", "llm_modelo_respaldo": ""}), trazar=False)
    pedidos = []

    def crear(**args):
        pedidos.append("tools" in args)
        if "tools" in args:
            r = httpx.Response(400, request=httpx.Request("POST", "http://x"))
            raise BadRequestError("Tool call validation failed", response=r, body=None)
        return N(choices=[N(message=N(content="¿Me indica la cédula?", tool_calls=None))], usage=None)

    m._cliente = N(chat=N(completions=N(create=crear)))
    r = m.completar(tamano="grande", mensajes=[{"role": "user", "content": "hola"}], herramientas=[{"type": "function"}])
    assert r.texto == "¿Me indica la cédula?" and pedidos == [True, False]
