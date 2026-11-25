"""Asistente interno: permisos del usuario del ERP, citas, memoria por sesión y valoración."""

import pytest
from sqlalchemy import select

from fuyu.agentes.asistente.modelos import AsistenteTurno
from fuyu.agentes.asistente.rutas import get_llm
from fuyu.conocimiento.rutas import get_embeber
from fuyu.erp.cliente import get_fabrica_erp
from fuyu.gateway.modelos import LlamadaHerramienta
from fuyu.main import app
from fuyu.nucleo.modelos import Tenant
from tests.conftest import tenant_id
from tests.orquestador.conftest import erp_mock  # noqa: F401  (fixture)
from tests.orquestador.fake import ModeloFalso, dice, embedding_falso, llama

COBRADOR = {"Authorization": "Bearer token-cobrador"}  # permisos: clientes.leer, estado_cuenta.leer, pagos.registrar
ADMIN = {"Authorization": "Bearer token-admin"}  # además: red.leer, reportes.leer, pagos.aprobar


@pytest.fixture
def asistente(client, db, erp_mock):  # noqa: F811
    """asistente(llm) deja la app usando ese modelo falso y el ERP simulado; el ISP tiene el módulo contratado."""
    t = db.get(Tenant, tenant_id())
    t.agentes = ["ventas", "asistente"]
    db.commit()

    def instalar(llm: ModeloFalso) -> ModeloFalso:
        app.dependency_overrides[get_llm] = lambda: llm
        app.dependency_overrides[get_fabrica_erp] = lambda: (lambda _t: erp_mock)
        app.dependency_overrides[get_embeber] = lambda: (lambda textos: [embedding_falso(x) for x in textos])
        return llm

    yield instalar
    for dep in (get_llm, get_fabrica_erp, get_embeber):
        app.dependency_overrides.pop(dep, None)


def preguntar(client, texto, headers=COBRADOR, **extra):
    return client.post("/asistente/chat", json={"mensaje": texto, **extra}, headers=headers)


def nombres_de_herramientas(llm: ModeloFalso, n=0) -> set[str]:
    return {t["function"]["name"] for t in llm.de("grande")[n]["herramientas"]}


# ---------- Permisos ----------

def test_cada_rol_solo_ve_las_herramientas_que_su_permiso_autoriza(client, asistente):
    llm = asistente(ModeloFalso(grande=[dice("a"), dice("b")]))
    preguntar(client, "hola", COBRADOR)
    preguntar(client, "hola", ADMIN)
    cobrador, admin = nombres_de_herramientas(llm, 0), nombres_de_herramientas(llm, 1)
    assert "servicio_cliente" not in cobrador and {"buscar_cliente", "estado_cuenta_cliente", "pagos_cliente"} <= cobrador
    assert "servicio_cliente" in admin
    assert "pasar_a_humano" not in cobrador | admin  # el personal no se traspasa a sí mismo
    assert {"buscar_conocimiento", "listar_planes"} <= cobrador  # sin permiso especial


def test_si_el_modelo_pide_lo_que_el_rol_no_puede_ver_se_le_niega_y_queda_auditado(client, asistente, db):
    llm = asistente(ModeloFalso(grande=[llama("servicio_cliente", {"cliente_id": 1}), dice("No tengo acceso a eso.")]))
    r = preguntar(client, "¿cuál es la IP de María Pérez?", COBRADOR)
    assert r.status_code == 200
    assert "sin_permiso" in llm.de("grande")[1]["mensajes"][-1]["content"]
    fila = db.scalars(select(LlamadaHerramienta)).one()
    assert (fila.agente, fila.herramienta, fila.resultado, fila.codigo) == ("asistente", "servicio_cliente", "denegado", "sin_permiso")


def test_el_admin_si_ve_la_informacion_de_red(client, asistente):
    llm = asistente(ModeloFalso(grande=[llama("servicio_cliente", {"cliente_id": 1}), dice("Su IP es 10.20.1.15.")]))
    assert preguntar(client, "IP de María", ADMIN).json()["respuesta"] == "Su IP es 10.20.1.15."
    assert "10.20.1.15" in llm.de("grande")[1]["mensajes"][-1]["content"]


# ---------- Autenticación ----------

def test_sin_jwt_o_con_jwt_invalido_no_hay_respuesta(client, asistente):
    asistente(ModeloFalso())
    assert preguntar(client, "hola", headers={}).status_code == 401
    assert preguntar(client, "hola", headers={"Authorization": "Bearer inventado"}).status_code == 401


def test_el_isp_debe_tener_contratado_el_asistente(client, asistente, db):
    asistente(ModeloFalso())
    db.get(Tenant, tenant_id()).agentes = ["ventas"]
    db.commit()
    assert preguntar(client, "hola").status_code == 403


def test_sin_llm_configurado_responde_503(client, db):
    db.get(Tenant, tenant_id()).agentes = ["asistente"]
    db.commit()
    assert preguntar(client, "hola").status_code == 503


# ---------- Datos, documentos y citas ----------

def test_consulta_de_deuda_con_fuentes_armadas_por_la_plataforma(client, asistente):
    llm = asistente(ModeloFalso(grande=[
        llama("buscar_cliente", {"nombre": "maria perez"}, id="c1"),
        llama("estado_cuenta_cliente", {"cliente_id": 1}, id="c2"),
        dice("María Pérez debe $70.00. Fuente: ERP.")]))
    r = preguntar(client, "¿cuánto debe María Pérez y desde cuándo?").json()
    assert r["respuesta"].startswith("María Pérez debe $70.00")
    assert {(f["tipo"], f["registro"]) for f in r["fuentes"]} == {("erp", "cliente C-0001"), ("erp", "cliente id 1")}
    assert '"deuda_total": 70.0' in llm.de("grande")[2]["mensajes"][-1]["content"]


def test_homonimos_piden_desambiguar(client, asistente):
    llm = asistente(ModeloFalso(grande=[llama("buscar_cliente", {"nombre": "juan perez"}), dice("¿Cuál es su cédula?")]))
    preguntar(client, "deuda de Juan Pérez")
    resultado = llm.de("grande")[1]["mensajes"][-1]["content"]
    assert '"varios": true' in resultado and "pida la cédula" in resultado


def test_pregunta_mixta_usa_datos_y_documentos_y_cita_ambos(client, asistente):
    asistente_llm = ModeloFalso(grande=[
        llama("buscar_conocimiento", {"consulta": "promoción cambio a plan 200"}, id="d1"),
        llama("estado_cuenta_cliente", {"cliente_id": 1}, id="d2"),
        dice("Aplica la promo de instalación gratuita; María no tiene deuda vencida.")])
    asistente(asistente_llm)
    client.post("/documentos", files={"archivo": ("promos.md", b"Promocion: cambio a plan 200 megas con instalacion gratuita este mes.")})
    r = preguntar(client, "¿qué promoción aplica si María pasa a 200 Mbps?").json()
    tipos = {f["tipo"] for f in r["fuentes"]}
    assert tipos == {"documento", "erp"} and any(f.get("cita") == "promos.md v1" for f in r["fuentes"])


# ---------- Sesión y valoración ----------

def test_la_memoria_es_por_sesion_y_por_usuario(client, asistente):
    llm = asistente(ModeloFalso(grande=[dice("Primera."), dice("Segunda."), dice("Otra sesión."), dice("Otro usuario.")]))
    preguntar(client, "pregunta uno", sesion="a")
    preguntar(client, "pregunta dos", sesion="a")
    preguntar(client, "pregunta tres", sesion="b")
    preguntar(client, "pregunta cuatro", headers=ADMIN, sesion="a")
    historiales = [[m["content"] for m in c["mensajes"][1:]] for c in llm.de("grande")]
    assert historiales[1] == ["pregunta uno", "Primera.", "pregunta dos"]
    assert historiales[2] == ["pregunta tres"]  # otra sesión: no arrastra la anterior
    assert historiales[3] == ["pregunta cuatro"]  # otro usuario, misma sesión: tampoco


def test_valoracion_solo_de_quien_recibio_la_respuesta(client, asistente, db):
    asistente(ModeloFalso(grande=[dice("Respuesta.")]))
    turno = preguntar(client, "hola").json()["id"]
    url = f"/asistente/respuestas/{turno}/valoracion"
    assert client.post(url, json={"valoracion": -1, "comentario": "faltó el monto"}, headers=COBRADOR).status_code == 204
    t = db.scalars(select(AsistenteTurno)).one()
    assert (t.valoracion, t.comentario, t.rol) == (-1, "faltó el monto", "cobrador")
    assert client.post(url, json={"valoracion": 1}, headers=ADMIN).status_code == 404  # otra persona
    assert client.post(url, json={"valoracion": 5}, headers=COBRADOR).status_code == 422


def test_si_el_modelo_falla_responde_502_sin_guardar_el_turno(client, asistente, db):
    asistente(ModeloFalso())  # sin guion: falla al primer uso
    assert preguntar(client, "hola").status_code == 502
    assert db.scalars(select(AsistenteTurno)).all() == []
