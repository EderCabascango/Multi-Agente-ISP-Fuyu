"""Tool Gateway: permisos por agente, identidad fijada por la plataforma, errores seguros y auditoría."""

import json
from datetime import date

import pytest
from sqlalchemy import select

from fuyu.erp.cliente import ErpNoConfigurado, erp_de_tenant
from fuyu.erp.contrato import TicketIn
from fuyu.erp.mock.app import CLAVE_MOCK
from fuyu.gateway import Contexto, ToolGateway
from fuyu.gateway.catalogo import CATALOGO
from fuyu.gateway.modelos import LlamadaHerramienta
from fuyu.nucleo.modelos import Tenant
from tests.gateway.conftest import CARLOS, MARIA, erp_caido, verificar, verificar_fuerte

PAGO = {"monto": "35.00", "fecha_pago": "2026-11-11", "banco": "Banco Pichincha", "nro_transaccion": "TX-9001"}


def nombres(gw) -> set[str]:
    return {h.nombre for h in gw.herramientas()}


# ---------- Permisos ----------

def test_cada_agente_ve_solo_sus_herramientas(gateway):
    assert nombres(gateway("pagos")) == {
        "verificar_cedula", "solicitar_codigo", "confirmar_codigo", "consultar_estado_cuenta", "consultar_servicio",
        "verificar_pago_duplicado", "registrar_pago", "registrar_comprobante", "buscar_conocimiento"}
    assert nombres(gateway("soporte")) == {
        "verificar_cedula", "solicitar_codigo", "confirmar_codigo", "consultar_estado_cuenta", "consultar_servicio",
        "consultar_incidentes", "crear_ticket", "consultar_ticket", "buscar_conocimiento"}
    assert nombres(gateway("ventas")) == {"listar_planes", "consultar_cobertura", "crear_prospecto", "crear_orden_instalacion",
                                     "buscar_conocimiento", "consultar_horarios_instalacion"}


def test_ningun_agente_puede_aprobar_ni_rechazar_pagos():
    assert not any("decidir" in n or "aprobar" in n or "rechazar" in n for n in CATALOGO)


def test_esquemas_no_exponen_campos_que_fija_la_plataforma(gateway):
    for agente in ("pagos", "soporte", "ventas"):
        for esquema in gateway(agente).esquemas():
            props = esquema["input_schema"].get("properties", {})
            assert not {"cliente_id", "telefono", "prospecto_id", "origen"} & set(props), esquema["name"]
            assert esquema["description"]


def test_agente_no_contratado_por_el_isp_no_tiene_herramientas(gateway, db, tenant):
    tenant.agentes = ["ventas"]
    db.commit()
    gw = gateway("pagos")
    assert gw.herramientas() == []
    r = gw.ejecutar("verificar_cedula", {"cedula": "1802345678"})
    assert (r.ok, r.codigo) == (False, "no_permitido")


def test_isp_inactivo_no_ejecuta_nada(gateway, db, tenant):
    tenant.activo = False
    db.commit()
    assert gateway("pagos").ejecutar("verificar_cedula", {"cedula": "1802345678"}).codigo == "no_permitido"


def test_herramienta_de_otro_agente_y_desconocida_se_deniegan_y_se_auditan(gateway, db):
    gw = gateway("ventas")
    assert gw.ejecutar("registrar_pago", PAGO).codigo == "no_permitido"
    assert gw.ejecutar("borrar_todo").codigo == "herramienta_desconocida"
    filas = db.scalars(select(LlamadaHerramienta).order_by(LlamadaHerramienta.id)).all()
    assert [(f.herramienta, f.resultado) for f in filas] == [("registrar_pago", "denegado"), ("borrar_todo", "denegado")]


# ---------- Identidad del cliente ----------

def test_el_modelo_no_puede_elegir_el_cliente(gateway):
    gw = gateway("pagos")
    verificar(gw)
    r = gw.ejecutar("registrar_pago", {**PAGO, "cliente_id": 4})
    assert (r.ok, r.codigo) == (False, "argumentos_invalidos")
    assert "cliente_id" in r.mensaje


def test_sin_verificar_no_se_consulta_nada_del_cliente(gateway):
    gw = gateway("pagos")
    for herramienta in ("consultar_estado_cuenta", "consultar_servicio", "verificar_pago_duplicado"):
        r = gw.ejecutar(herramienta, {"banco": "Banco Pichincha", "nro_transaccion": "TX-1"} if "duplicado" in herramienta else {})
        assert (r.ok, r.codigo) == (False, "verificacion_requerida"), herramienta
    assert gw.contexto.cliente_id is None


def test_el_numero_de_whatsapp_no_identifica_a_nadie(gateway):
    """El gateway nunca identifica por teléfono: el nivel «numero» lo concede solo la capa de conversación (ver test_orquestador)."""
    gw = gateway("pagos", telefono=MARIA)
    assert gw.ejecutar("consultar_servicio").codigo == "verificacion_requerida"
    assert gw.ejecutar("registrar_pago", PAGO).codigo == "verificacion_requerida"


def test_con_la_cedula_se_verifica_y_se_fija_el_cliente(gateway):
    gw = gateway("pagos", telefono=MARIA)
    r = verificar(gw)
    assert r.datos["verificado"] and r.datos["nivel"] == "basica" and r.datos["titular"] == "María"
    assert r.datos["el_numero_es_el_registrado"] is True
    assert "cedula" not in r.datos and "direccion" not in r.datos  # datos mínimos: solo el nombre de pila
    assert gw.contexto.cliente_id == 1
    assert gw.ejecutar("consultar_estado_cuenta").codigo == "verificacion_requerida"  # el saldo pide verificación fuerte


# ---------- Pagos ----------

def test_flujo_de_pagos_y_duplicado(gateway):
    gw = gateway("pagos")
    verificar(gw)
    assert gw.ejecutar("verificar_pago_duplicado", {"banco": PAGO["banco"], "nro_transaccion": "TX-9001"}).datos == {
        "duplicado": False}
    r = gw.ejecutar("registrar_pago", PAGO)
    assert r.ok and r.datos["estado"] == "pendiente_validacion" and r.datos["cliente_id"] == 1
    d = gw.ejecutar("verificar_pago_duplicado", {"banco": PAGO["banco"], "nro_transaccion": "TX-9001"}).datos
    assert d == {"duplicado": True, "es_de_este_cliente": True, "estados": ["pendiente_validacion"]}


def test_duplicado_de_otro_cliente_no_revela_su_pago(gateway, erp_mock):
    a = gateway("pagos", telefono=MARIA, conversacion="a")
    verificar(a)
    a.ejecutar("registrar_pago", PAGO)
    b = gateway("pagos", telefono=CARLOS, conversacion="b")
    verificar(b)
    d = b.ejecutar("verificar_pago_duplicado", {"banco": PAGO["banco"], "nro_transaccion": "TX-9001"}).datos
    assert d == {"duplicado": True, "es_de_este_cliente": False, "estados": ["pendiente_validacion"]}


def test_repetir_la_misma_llamada_no_duplica_el_pago(gateway, erp_mock):
    gw = gateway("pagos")
    verificar(gw)
    p1 = gw.ejecutar("registrar_pago", PAGO).datos
    p2 = gw.ejecutar("registrar_pago", PAGO).datos
    assert p1["id"] == p2["id"]
    assert len(erp_mock.buscar_pagos(nro_transaccion="TX-9001")) == 1


def test_pago_invalido_se_rechaza_antes_de_llegar_al_erp(gateway):
    gw = gateway("pagos")
    verificar(gw)
    r = gw.ejecutar("registrar_pago", {**PAGO, "monto": "-5"})
    assert (r.ok, r.codigo) == (False, "argumentos_invalidos") and "monto" in r.mensaje


# ---------- Soporte ----------

def test_ticket_y_consulta_solo_de_este_cliente(gateway, erp_mock):
    ajeno = erp_mock.crear_ticket(TicketIn(cliente_id=4, categoria="wifi", resumen="Ticket de otro cliente"))
    gw = gateway("soporte")
    verificar(gw)
    t = gw.ejecutar("crear_ticket", {"categoria": "sin_servicio", "resumen": "Sin internet desde la mañana, ya reinició"})
    assert t.ok and t.datos["cliente_id"] == 1
    assert gw.ejecutar("consultar_ticket", {"ticket_id": t.datos["id"]}).ok
    r = gw.ejecutar("consultar_ticket", {"ticket_id": ajeno.id})
    assert (r.ok, r.codigo) == (False, "no_encontrado")


def test_incidentes_de_la_zona_del_cliente(gateway):
    gw = gateway("soporte")
    verificar(gw)
    r = gw.ejecutar("consultar_incidentes")
    assert r.ok and r.datos["zona"] == "Latacunga Centro"


# ---------- Ventas ----------

def test_flujo_de_ventas_con_prospecto_de_la_conversacion(gateway):
    gw = gateway("ventas", telefono="593987654321")
    assert gw.ejecutar("listar_planes").ok
    assert gw.ejecutar("crear_orden_instalacion", {"plan_id": 2}).codigo == "prospecto_no_registrado"
    p = gw.ejecutar("crear_prospecto", {"nombre": "Ana Lema", "plan_id": 2})
    assert p.ok and p.datos["telefono"] == "593987654321"  # el teléfono sale de la conversación
    o = gw.ejecutar("crear_orden_instalacion", {"plan_id": 2})
    assert o.ok and o.datos["prospecto_id"] == p.datos["id"]


def test_cobertura_exige_ubicacion(gateway):
    gw = gateway("ventas")
    assert gw.ejecutar("consultar_cobertura", {}).codigo == "argumentos_invalidos"
    assert gw.ejecutar("consultar_cobertura", {"latitud": -0.93}).codigo == "argumentos_invalidos"


# ---------- Fallos del ERP ----------

def test_erp_caido_devuelve_error_generico(gateway):
    r = gateway("ventas", erp=erp_caido()).ejecutar("listar_planes")
    assert (r.ok, r.codigo) == (False, "erp_no_disponible")
    assert "503" not in r.mensaje  # sin detalles internos para el modelo


def test_isp_sin_erp_configurado(db, tenant, contacto):
    gw = ToolGateway(db, Contexto(tenant=tenant, agente="ventas", conversacion="c", contacto=contacto()),
                     fabrica_erp=erp_de_tenant)
    assert gw.ejecutar("listar_planes").codigo == "erp_no_configurado"


def test_resultado_a_texto_es_json(gateway):
    r = gateway("ventas").ejecutar("listar_planes")
    datos = json.loads(r.a_texto())
    assert datos["ok"] is True and datos["datos"][0]["nombre"]
    assert json.loads(gateway("ventas").ejecutar("x").a_texto())["ok"] is False


# ---------- Auditoría ----------

def test_cada_llamada_queda_auditada_con_su_tenant_y_conversacion(gateway, db, tenant):
    gw = gateway("pagos", conversacion="conv-77")
    verificar(gw)
    gw.ejecutar("registrar_pago", {**PAGO, "monto": "0"})
    filas = db.scalars(select(LlamadaHerramienta).order_by(LlamadaHerramienta.id)).all()
    assert [(f.herramienta, f.resultado, f.codigo) for f in filas] == [
        ("verificar_cedula", "ok", None), ("registrar_pago", "error", "argumentos_invalidos")]
    assert [(f.cliente_id, f.nivel) for f in filas] == [(1, "basica"), (1, "basica")]  # a quién y con qué nivel
    assert all(f.tenant_id == tenant.id and f.conversacion == "conv-77" and f.agente == "pagos" for f in filas)
    assert filas[0].contacto_id is not None


def test_escrituras_quedan_en_la_auditoria_del_erp(gateway, erp_mock):
    gw = gateway("soporte", conversacion="conv-9")
    verificar(gw)
    gw.ejecutar("consultar_servicio")  # una lectura no se audita en el ERP
    assert gw.ejecutar("crear_ticket", {"categoria": "wifi", "resumen": "Wifi lento en toda la casa"}).ok
    registros = erp_mock._http.get("/_mock/auditoria", headers={"X-API-Key": CLAVE_MOCK}).json()
    assert [(r["agente"], r["accion"], r["conversacion"]) for r in registros] == [
        ("soporte", "herramienta.crear_ticket", "conv-9")]


def test_aislamiento_de_la_auditoria_entre_isps(gateway, db, tenant):
    otro = Tenant(slug="isp-b", nombre="ISP B", agentes=["ventas"], ics_token="tok-isp-b")
    db.add(otro)
    db.commit()
    gateway("ventas").ejecutar("listar_planes")
    gateway("ventas", t=otro).ejecutar("listar_planes")
    por_tenant = {f.tenant_id for f in db.scalars(select(LlamadaHerramienta)).all()}
    assert por_tenant == {tenant.id, otro.id}
    for t in (tenant, otro):
        assert len(db.scalars(select(LlamadaHerramienta).where(LlamadaHerramienta.tenant_id == t.id)).all()) == 1
