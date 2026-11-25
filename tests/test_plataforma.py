"""Ensamblado de la plataforma: qué módulos de agentes se habilitan y qué rutas exponen."""

import pytest
from fastapi.testclient import TestClient

from fuyu.agentes import IMPLEMENTADOS, cargar
from fuyu.main import create_app
from fuyu.nucleo.config import get_settings


def test_health_informa_version_y_agentes(client):
    r = client.get("/health", headers={"X-API-Key": ""}).json()
    assert r["status"] == "ok"
    assert r["agentes"] == ["ventas", "asistente"]
    assert r["version"]


def test_cargar_agentes_conocidos():
    assert [m.nombre for m in cargar(list(IMPLEMENTADOS))] == list(IMPLEMENTADOS)


def test_agente_desconocido_falla_con_mensaje_claro():
    with pytest.raises(ValueError, match="inexistente"):
        cargar(["ventas", "inexistente"])


def test_sin_agentes_no_se_exponen_sus_rutas(monkeypatch):
    monkeypatch.setenv("AGENTES_HABILITADOS", "")
    get_settings.cache_clear()
    try:
        app = create_app()
        rutas = set(app.openapi()["paths"])
        assert "/citas" not in rutas and "/leads" not in rutas
        assert "/webhook" in rutas and "/health" in rutas  # el canal y el sistema siguen
        assert TestClient(app).get("/health").json()["agentes"] == []
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_errores_de_dominio_se_traducen_a_http(client):
    # NoEncontrado (módulo ventas) -> 404 registrado por el catálogo, no por main
    assert client.get("/citas/999999").status_code == 404
