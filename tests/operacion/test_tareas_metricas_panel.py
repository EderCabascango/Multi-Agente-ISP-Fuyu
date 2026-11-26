"""Tareas de mantenimiento, métricas, panel web y comprobación de salud."""

from datetime import timedelta

import pytest
from sqlalchemy import select, text

from fuyu import tareas
from fuyu.agentes.asistente.modelos import AsistenteTurno
from fuyu.canales.whatsapp.cliente import ClienteSimulado
from fuyu.canales.whatsapp.modelos import Mensaje
from fuyu.cola import get_cola
from fuyu.gateway.modelos import LlamadaHerramienta
from fuyu.main import app
from fuyu.nucleo.config import get_settings
from fuyu.nucleo.db import get_engine
from fuyu.nucleo.modelos import Contacto
from tests.conftest import AHORA, tenant_id
from tests.gateway.conftest import tenant  # noqa: F401  (fixture)
from tests.operacion.conftest import MARIA, operar  # noqa: F401  (fixtures)
from tests.orquestador.fake import ModeloFalso, clasif, dice, llama


MEDIODIA = AHORA + timedelta(hours=4)  # 12:00 en Ecuador: dentro del horario comercial del seguimiento


@pytest.fixture
def contacto_con_historia(db):
    c = Contacto(tenant_id=tenant_id(), telefono=MARIA)
    db.add(c)
    db.commit()
    return c


def mensaje(db, c, dias_atras: int, texto="hola"):
    m = Mensaje(tenant_id=tenant_id(), contacto_id=c.id, direccion="entrante", tipo="text", texto=texto)
    db.add(m)
    db.flush()
    db.execute(text("UPDATE mensajes SET creado = :t WHERE id = :i"), {"t": AHORA - timedelta(days=dias_atras), "i": m.id})
    db.commit()


# ---------- Tareas ----------

def test_la_retencion_borra_mensajes_viejos_y_vacia_argumentos_de_la_auditoria(db, contacto_con_historia):
    mensaje(db, contacto_con_historia, 400, "muy viejo")
    mensaje(db, contacto_con_historia, 10, "reciente")
    for dias in (120, 5):
        f = LlamadaHerramienta(tenant_id=tenant_id(), agente="pagos", herramienta="registrar_pago", conversacion="c",
                               argumentos={"nro_transaccion": "TX-1"}, resultado="ok", detalle="detalle")
        db.add(f)
        db.flush()
        db.execute(text("UPDATE llamadas_herramienta SET creado = :t WHERE id = :i"), {"t": AHORA - timedelta(days=dias), "i": f.id})
    db.commit()

    hecho = tareas.ejecutar(db, AHORA, fabrica=lambda _t: ClienteSimulado())
    assert hecho["mensajes_borrados"] == 1 and hecho["argumentos_vaciados"] == 1
    assert [m.texto for m in db.scalars(select(Mensaje))] == ["reciente"]
    args = sorted((f.argumentos for f in db.scalars(select(LlamadaHerramienta))), key=len)
    assert args == [{}, {"nro_transaccion": "TX-1"}]  # la vieja quedó vacía; la reciente intacta
    assert tareas.ejecutar(db, AHORA, fabrica=lambda _t: ClienteSimulado())["mensajes_borrados"] == 0  # idempotente


def test_una_tarea_que_falla_no_impide_las_demas(db, monkeypatch):
    def rota(*a, **k):
        raise RuntimeError("falló")

    monkeypatch.setattr(tareas, "enviar_seguimientos", rota)
    hecho = tareas.ejecutar(db, AHORA, fabrica=lambda _t: ClienteSimulado())
    assert hecho["seguimientos"] == -1 and hecho["mensajes_borrados"] == 0


def _ocupar(nombre):
    """Simula a otra instancia que ya está corriendo esa tarea (candado de Postgres en su propia conexión)."""
    cn = get_engine().connect()
    assert cn.scalar(text("SELECT pg_try_advisory_lock(hashtext('fuyu_tarea_' || :n))"), {"n": nombre})
    return cn


def test_dos_instancias_no_corren_la_misma_tarea_a_la_vez(db):
    otra = _ocupar("seguimientos")
    try:
        hecho = tareas.ejecutar(db, AHORA, fabrica=lambda _t: ClienteSimulado())
    finally:
        otra.execute(text("SELECT pg_advisory_unlock(hashtext('fuyu_tarea_seguimientos'))"))
        otra.close()
    assert hecho["seguimientos"] is None  # la saltó: ya la corría otra instancia
    assert hecho["mensajes_borrados"] == 0  # pero las demás tareas sí corrieron
    assert tareas.ejecutar(db, AHORA, fabrica=lambda _t: ClienteSimulado())["seguimientos"] == 0  # libre otra vez


def test_el_candado_es_por_tarea_y_se_libera_si_la_tarea_falla(db, monkeypatch):
    def rota(*a, **k):
        raise RuntimeError("falló")

    monkeypatch.setattr(tareas, "enviar_seguimientos", rota)
    assert tareas.ejecutar(db, AHORA, fabrica=lambda _t: ClienteSimulado())["seguimientos"] == -1
    otra = _ocupar("seguimientos")  # si el candado hubiera quedado tomado, esto fallaría
    otra.execute(text("SELECT pg_advisory_unlock(hashtext('fuyu_tarea_seguimientos'))"))
    otra.close()


def test_los_seguimientos_no_se_duplican_aunque_dos_corridas_se_solapen(db, tenant):
    tenant.agentes = ["ventas"]
    c = Contacto(tenant_id=tenant.id, telefono="593987654321", agente_activo="ventas",
                 ultimo_mensaje_entrante=MEDIODIA - timedelta(hours=5))
    db.add(c)
    db.commit()
    wa = ClienteSimulado()
    otra = _ocupar("seguimientos")  # una segunda corrida simultánea no puede entrar
    try:
        assert tareas.ejecutar(db, MEDIODIA, fabrica=lambda _t: wa)["seguimientos"] is None
    finally:
        otra.execute(text("SELECT pg_advisory_unlock(hashtext('fuyu_tarea_seguimientos'))"))
        otra.close()
    assert tareas.ejecutar(db, MEDIODIA, fabrica=lambda _t: wa)["seguimientos"] == 1
    assert tareas.ejecutar(db, MEDIODIA, fabrica=lambda _t: wa)["seguimientos"] == 0
    assert len(wa.enviados) == 1


# ---------- Métricas ----------

def test_metricas_del_isp(client, operar, db, reloj):
    from fuyu.nucleo.modelos import Tenant

    db.get(Tenant, tenant_id()).limite_tokens_mes = 1000
    db.add(AsistenteTurno(tenant_id=tenant_id(), usuario_id=2, rol="cobrador", sesion="s", pregunta="p", respuesta="r", valoracion=1))
    db.commit()
    o = operar(ModeloFalso(pequeno=[clasif("deuda"), clasif("otro")],
                           grande=[llama("consultar_estado_cuenta"), dice("Debe $70.")], tokens=(100, 20)), privacidad=False)
    o.verificar()
    o.enviar("cuánto debo?", wamid="a")
    o.enviar("quiero hablar con una persona", wamid="b")  # traspaso

    m = client.get("/metricas", params={"dias": 30}).json()
    assert m["conversaciones"]["traspasos"] == 1 and m["conversaciones"]["esperando_a_una_persona"] == 1
    assert m["herramientas"]["llamadas"] == 1 and m["herramientas"]["por_herramienta"]["consultar_estado_cuenta"] == {"ok": 1}
    assert m["herramientas"]["tasa_error"] == 0.0
    assert m["asistente"] == {"consultas": 1, "por_rol": {"cobrador": 1}, "valoracion": {"util": 1, "no_util": 0}}
    assert m["uso_llm"]["tokens"] == 360 and m["uso_llm"]["porcentaje_del_limite"] == 0.36  # 3 llamadas: clasificar, herramienta, respuesta
    assert m["ventas"]["conversion"] is None  # sin prospectos no hay tasa que inventar


def test_las_metricas_no_mezclan_isps(client, client_superadmin, contacto_con_historia, db):
    b = client_superadmin.post("/admin/tenants", json={"slug": "isp-b", "nombre": "ISP B", "agentes": ["ventas"]}).json()
    clave = client_superadmin.post(f"/admin/tenants/{b['id']}/claves", json={"nombre": "ERP"}).json()["clave"]
    m = client.get("/metricas", headers={"X-API-Key": clave}).json()
    assert m["conversaciones"]["nuevas"] == 0 and m["herramientas"]["llamadas"] == 0
    assert client.get("/metricas").json()["conversaciones"]["nuevas"] == 1


def test_metricas_exige_clave(client):
    assert client.get("/metricas", headers={"X-API-Key": "mala"}).status_code == 401
    assert client.get("/metricas", params={"dias": 0}).status_code == 422


# ---------- Panel ----------

def test_el_panel_se_sirve_sin_scripts_en_linea_y_con_csp(client):
    r = client.get("/panel", headers={})
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "'unsafe-inline'" not in csp and "frame-ancestors 'none'" in csp
    assert "<script src=\"/panel/panel.js\">" in r.text and "onclick=" not in r.text
    assert client.get("/panel/panel.js").status_code == 200 and client.get("/panel/panel.css").status_code == 200


def test_el_panel_no_inserta_texto_de_la_api_como_html(client):
    js = client.get("/panel/panel.js").text
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js and "document.write" not in js


# ---------- Salud ----------

def test_ready_comprueba_base_y_cola(client):
    assert client.get("/ready").json() == {"db": "ok", "cola": "sin_configurar"}

    class Caida:
        def responde(self):
            return False

    app.dependency_overrides[get_cola] = lambda: Caida()
    try:
        # /ready usa get_cola() directo (no Depends): se prueba con la función real
        import fuyu.main as principal
        original = principal.get_cola
        principal.get_cola = lambda: Caida()
        r = client.get("/ready")
        principal.get_cola = original
    finally:
        app.dependency_overrides.pop(get_cola, None)
    assert r.status_code == 503 and r.json()["cola"] == "caida"
