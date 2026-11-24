from sqlalchemy import select

from fuyu.canales.whatsapp.modelos import Mensaje
from fuyu.nucleo.modelos import Contacto
from tests.conftest import CLAVE_FUYU


def test_simular_eco(client, db):
    r = client.post("/simular", json={"telefono": "0982892471", "texto": "Hola"})
    assert r.status_code == 200
    datos = r.json()
    assert datos["telefono"] == "593982892471"
    assert [x["legible"] for x in datos["respuestas"]] == ["Eco: Hola"]
    assert datos["respuestas"][0]["payload_meta"]["to"] == "593982892471"
    # Usa el mismo circuito que el webhook: crea el contacto y guarda el historial
    assert db.scalar(select(Contacto)).telefono == "593982892471"
    assert len(db.scalars(select(Mensaje)).all()) == 2


def test_simular_mismo_cliente_en_distintos_formatos(client, db):
    client.post("/simular", json={"telefono": "0982892471", "texto": "Hola"})
    client.post("/simular", json={"telefono": "+593 98 289 2471", "texto": "Hola otra vez"})
    assert len(db.scalars(select(Contacto)).all()) == 1


def test_simular_botones_y_lista(client):
    b = client.post("/simular", json={"telefono": "0982892471", "texto": "botones"}).json()["respuestas"][0]
    assert b["mensaje"]["tipo"] == "botones"
    assert "[Opción 1]" in b["legible"]
    assert b["payload_meta"]["interactive"]["type"] == "button"

    l = client.post("/simular", json={"telefono": "0982892471", "texto": "lista"}).json()["respuestas"][0]
    assert l["mensaje"]["tipo"] == "lista"
    assert l["payload_meta"]["interactive"]["type"] == "list"


def test_simular_tocar_un_boton(client):
    r = client.post("/simular", json={"telefono": "0982892471", "respuesta_id": "op_1", "texto": "Opción 1"})
    assert r.json()["respuestas"][0]["legible"] == "Eco: eligió «Opción 1» (id: op_1)"


def test_simular_validaciones(client):
    assert client.post("/simular", json={"telefono": "0982892471"}).status_code == 422
    assert client.post("/simular", json={"telefono": "123", "texto": "Hola"}).status_code == 422
    assert client.post("/simular", json={"telefono": "0982892471", "texto": "Hola"},
                       headers={"X-API-Key": "mala"}).status_code == 401


def test_simular_no_existe_en_prod(monkeypatch):
    from fastapi.testclient import TestClient

    from fuyu.nucleo.config import get_settings
    from fuyu.main import create_app

    monkeypatch.setenv("ENTORNO", "prod")
    for var in ("OPENAI_API_KEY", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.setenv(var, "x")
    get_settings.cache_clear()
    try:
        app_prod = create_app()
        with TestClient(app_prod) as c:
            r = c.post("/simular", json={"telefono": "0982892471", "texto": "Hola"},
                       headers={"X-API-Key": CLAVE_FUYU})
            assert r.status_code == 404
            assert c.get("/health").status_code == 200
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_prod_exige_secretos_de_plataforma(monkeypatch):
    import pytest
    from pydantic import ValidationError

    from fuyu.nucleo.config import Settings

    monkeypatch.setenv("ENTORNO", "prod")
    monkeypatch.setenv("CLAVE_SECRETOS", "")
    with pytest.raises(ValidationError, match="CLAVE_SECRETOS"):
        Settings()
