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
