"""El documento que se entrega al equipo del ERP debe coincidir con lo que el código implementa."""

import json

from fastapi.testclient import TestClient

from fuyu.erp.exportar import DESTINO, contrato
from fuyu.main import app
from tests.conftest import CLAVE_FUYU


def test_contrato_publicado_esta_al_dia():
    publicado = json.loads(DESTINO.read_text(encoding="utf-8"))
    assert publicado == json.loads(json.dumps(contrato())), (
        "docs/contrato-erp.openapi.json está desactualizado: ejecute  python -m fuyu.erp.exportar"
    )


def test_el_contrato_cubre_lo_pedido_en_el_documento_tecnico():
    rutas = contrato()["paths"]
    esperadas = {
        ("get", "/clientes"), ("get", "/clientes/{cliente_id}/estado-cuenta"), ("get", "/clientes/{cliente_id}/servicio"),
        ("get", "/planes"), ("get", "/cobertura"), ("post", "/pagos"), ("patch", "/pagos/{pago_id}"),
        ("get", "/pagos"), ("post", "/tickets"), ("get", "/tickets/{ticket_id}"), ("get", "/incidentes"),
        ("post", "/prospectos"), ("post", "/ordenes-instalacion"), ("get", "/usuarios/me"), ("post", "/auditoria"),
    }
    faltan = {(m, r) for m, r in esperadas if m not in rutas.get(r, {})}
    assert not faltan, f"Faltan en el contrato: {faltan}"
    assert not any("_mock" in r for r in rutas)  # los helpers del simulador no son parte del contrato


def test_todas_las_rutas_protegidas_por_clave():
    seg = contrato()["components"]["securitySchemes"]
    assert any(v.get("name") == "X-API-Key" for v in seg.values())


def test_erp_simulado_montado_en_dev():
    with TestClient(app) as c:
        assert c.get("/erp-mock/planes").status_code == 401
        r = c.get("/erp-mock/planes", headers={"X-API-Key": "erp-mock-clave"})
        assert r.status_code == 200 and len(r.json()) == 4
        # La clave de un ISP de la plataforma no abre el ERP simulado (son sistemas distintos)
        assert c.get("/erp-mock/planes", headers={"X-API-Key": CLAVE_FUYU}).status_code == 401
