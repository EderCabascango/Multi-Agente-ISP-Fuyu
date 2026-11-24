"""El cliente HTTP contra el ERP simulado: cada operación del contrato de punta a punta."""

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from fuyu.erp.cliente import (
    ClienteErp,
    ErpConflicto,
    ErpDatosInvalidos,
    ErpNoAutorizado,
    ErpNoEncontrado,
)
from fuyu.erp.contrato import (
    AuditoriaIn,
    DecisionPago,
    OrdenInstalacionIn,
    PagoIn,
    ProspectoIn,
    TicketIn,
)
from tests.erp.conftest import D, HOY

MARIA, JUAN_AL_DIA, JUAN_ANDRADE, CARLOS = 1, 2, 3, 4


def pago(cliente=MARIA, monto="35.00", nro="TX-1001", banco="Banco Pichincha", **extra):
    return PagoIn(cliente_id=cliente, monto=D(monto), fecha_pago=HOY, banco=banco, nro_transaccion=nro, **extra)


# ---------- Clientes ----------

def test_buscar_por_telefono_y_cedula(erp):
    [c] = erp.buscar_clientes(telefono="593982892471")
    assert (c.id, c.nombre, c.estado, c.zona) == (MARIA, "María Pérez", "activo", "Latacunga Centro")
    assert erp.buscar_clientes(cedula="1802345678")[0].id == MARIA
    assert erp.buscar_clientes(telefono="+593 98 289 2471")[0].id == MARIA  # tolera formato
    assert erp.buscar_clientes(telefono="593000000000") == []


def test_homonimos_devuelven_varios_para_desambiguar(erp):
    assert {c.id for c in erp.buscar_clientes(nombre="juan perez")} == {JUAN_AL_DIA, JUAN_ANDRADE}
    assert [c.id for c in erp.buscar_clientes(nombre="MARIA PEREZ")] == [MARIA]  # sin acentos ni mayúsculas
    assert [c.id for c in erp.buscar_clientes(nombre="juan perez", cedula="0501234567")] == [JUAN_ANDRADE]


def test_buscar_sin_filtros_es_invalido(erp):
    with pytest.raises(ErpDatosInvalidos):
        erp.buscar_clientes()


def test_estado_de_cuenta_con_deuda(erp):
    ec = erp.estado_cuenta(MARIA)
    assert ec.deuda_total == D("70.00") and isinstance(ec.deuda_total, Decimal)
    assert [f.estado for f in ec.facturas_pendientes] == ["vencida", "pendiente"]
    assert ec.dias_mora == 25
    assert ec.proximo_vencimiento == date(2026, 11, 16)
    assert ec.ultimo_pago.monto == D("35.00")


def test_estado_de_cuenta_al_dia(erp):
    ec = erp.estado_cuenta(JUAN_AL_DIA)
    assert ec.deuda_total == D("0.00") and ec.facturas_pendientes == [] and ec.dias_mora == 0


def test_servicio(erp):
    assert erp.servicio(MARIA).estado == "activo"
    s = erp.servicio(JUAN_ANDRADE)
    assert s.estado == "suspendido_por_deuda" and s.suspendido_desde is not None and s.plan.nombre == "Hogar 100"
    assert erp.servicio(CARLOS).estado == "suspendido_tecnico"


def test_cliente_inexistente(erp):
    with pytest.raises(ErpNoEncontrado):
        erp.estado_cuenta(999)
    with pytest.raises(ErpNoEncontrado):
        erp.servicio(999)


# ---------- Planes y cobertura ----------

def test_solo_planes_vigentes(erp):
    nombres = [p.nombre for p in erp.planes()]
    assert nombres == ["Hogar 50", "Hogar 100", "Hogar 200", "Empresa 300"]


def test_cobertura_por_ubicacion(erp):
    c = erp.cobertura(latitud=-0.9340, longitud=-78.6170)
    assert c.hay_cobertura and c.nap_cercana == "NAP-LAT-01" and c.zona == "Latacunga Centro"
    assert c.distancia_m < 200 and 4 in c.planes_ids  # el plan empresarial se ofrece en el centro
    lejos = erp.cobertura(latitud=-0.2, longitud=-78.5)
    assert not lejos.hay_cobertura and lejos.observacion


def test_cobertura_por_sector(erp):
    assert erp.cobertura(sector="latacunga centro").hay_cobertura
    pujili = erp.cobertura(sector="Pujilí")
    assert pujili.hay_cobertura and 4 not in pujili.planes_ids
    salcedo = erp.cobertura(sector="Salcedo")  # NAP sin puertos libres
    assert not salcedo.hay_cobertura and salcedo.zona == "Salcedo" and "lista de espera" in salcedo.observacion
    assert not erp.cobertura(sector="Narnia").hay_cobertura


def test_cobertura_pide_ubicacion_o_sector(erp):
    with pytest.raises(ErpDatosInvalidos):
        erp.cobertura()
    with pytest.raises(ErpDatosInvalidos):
        erp.cobertura(latitud=-0.93)


# ---------- Pagos ----------

def test_registrar_pago_nace_pendiente(erp):
    p = erp.registrar_pago(pago(riesgo=10, validaciones={"cuenta_destino": True}, hash_imagen="ab12"))
    assert p.estado == "pendiente_validacion" and p.riesgo == 10 and p.validaciones == {"cuenta_destino": True}
    assert erp.buscar_pagos(cliente_id=MARIA)[0].id == p.id


def test_pago_duplicado_se_detecta(erp):
    erp.registrar_pago(pago())
    assert [p.nro_transaccion for p in erp.buscar_pagos(banco="banco pichincha", nro_transaccion="TX-1001")] == ["TX-1001"]
    with pytest.raises(ErpConflicto, match="Ya existe el pago"):
        erp.registrar_pago(pago(cliente=JUAN_AL_DIA))  # mismo banco y nro de transacción, otro cliente


def test_idempotencia_no_duplica_pagos(erp):
    a = erp.registrar_pago(pago(), clave_idempotencia="conv-77-msg-3")
    b = erp.registrar_pago(pago(), clave_idempotencia="conv-77-msg-3")
    assert a.id == b.id and len(erp.buscar_pagos()) == 1


def test_pago_de_cliente_inexistente(erp):
    with pytest.raises(ErpNoEncontrado):
        erp.registrar_pago(pago(cliente=999))


def test_aprobar_pago_aplica_a_facturas_y_notifica(erp, eventos):
    p = erp.registrar_pago(pago(monto="35.00"))
    aprobado = erp.decidir_pago(p.id, DecisionPago(accion="aprobar", usuario="lucia"))
    assert aprobado.estado == "aprobado" and aprobado.decidido_por == "lucia"
    ec = erp.estado_cuenta(MARIA)
    assert ec.deuda_total == D("35.00") and ec.dias_mora == 0  # saldó la vencida
    assert [e["tipo"] for e in eventos()] == ["pago.aprobado"]


def test_pago_que_deja_al_dia_reactiva_el_servicio(erp, eventos):
    p = erp.registrar_pago(pago(cliente=JUAN_ANDRADE, monto="105.00", nro="TX-2002"))
    erp.decidir_pago(p.id, DecisionPago(accion="aprobar", usuario="lucia"))
    assert erp.servicio(JUAN_ANDRADE).estado == "activo"
    assert [e["tipo"] for e in eventos()] == ["pago.aprobado", "servicio.reactivado"]


def test_pago_parcial_no_reactiva(erp):
    p = erp.registrar_pago(pago(cliente=JUAN_ANDRADE, monto="35.00", nro="TX-3003"))
    erp.decidir_pago(p.id, DecisionPago(accion="aprobar", usuario="lucia"))
    assert erp.servicio(JUAN_ANDRADE).estado == "suspendido_por_deuda"
    assert erp.estado_cuenta(JUAN_ANDRADE).deuda_total == D("70.00")


def test_rechazar_pago_exige_motivo(erp, eventos):
    p = erp.registrar_pago(pago())
    with pytest.raises(ErpDatosInvalidos):
        erp.decidir_pago(p.id, DecisionPago(accion="rechazar", usuario="lucia"))
    r = erp.decidir_pago(p.id, DecisionPago(accion="rechazar", usuario="lucia", motivo="Comprobante editado"))
    assert r.estado == "rechazado" and r.motivo_rechazo == "Comprobante editado"
    assert erp.estado_cuenta(MARIA).deuda_total == D("70.00")  # no se aplicó nada
    assert [e["tipo"] for e in eventos()] == ["pago.rechazado"]


def test_pago_ya_decidido_no_se_decide_otra_vez(erp):
    p = erp.registrar_pago(pago())
    erp.decidir_pago(p.id, DecisionPago(accion="aprobar", usuario="lucia"))
    with pytest.raises(ErpConflicto):
        erp.decidir_pago(p.id, DecisionPago(accion="aprobar", usuario="lucia"))
    with pytest.raises(ErpNoEncontrado):
        erp.decidir_pago(999, DecisionPago(accion="aprobar", usuario="lucia"))


# ---------- Soporte ----------

def test_ticket_e_idempotencia(erp):
    d = TicketIn(cliente_id=MARIA, categoria="sin_servicio", resumen="Luz LOS roja; ya reinició la ONU")
    t = erp.crear_ticket(d, clave_idempotencia="conv-9")
    assert t.estado == "abierto" and t.prioridad == "media"
    assert erp.crear_ticket(d, clave_idempotencia="conv-9").id == t.id
    assert erp.ver_ticket(t.id).resumen == d.resumen
    with pytest.raises(ErpNoEncontrado):
        erp.ver_ticket(999)
    with pytest.raises(ErpDatosInvalidos):
        erp.crear_ticket(TicketIn.model_construct(cliente_id=MARIA, categoria="sin_servicio", resumen="x" * 5, prioridad="urgente"))


def test_incidentes_por_zona(erp):
    assert [i.zona for i in erp.incidentes(zona="salcedo")] == ["Salcedo"]
    assert erp.incidentes(zona="Latacunga Centro") == []
    assert len(erp.incidentes()) == 1


# ---------- Ventas ----------

def test_prospecto_y_orden(erp):
    p = erp.crear_prospecto(ProspectoIn(nombre="Ana Torres", telefono="593981112233", cedula="1712345678",
                                        direccion="Calle 1", latitud=-0.93, longitud=-78.61, plan_id=2))
    o = erp.crear_orden(OrdenInstalacionIn(prospecto_id=p.id, plan_id=2))
    assert o.estado == "pendiente"
    visita = datetime(2026, 11, 14, 10, tzinfo=timezone.utc)
    assert erp.crear_orden(OrdenInstalacionIn(prospecto_id=p.id, plan_id=2, fecha_visita=visita)).estado == "agendada"


def test_orden_valida_prospecto_y_plan(erp):
    p = erp.crear_prospecto(ProspectoIn(nombre="Ana Torres", telefono="593981112233"))
    with pytest.raises(ErpNoEncontrado):
        erp.crear_orden(OrdenInstalacionIn(prospecto_id=999, plan_id=2))
    with pytest.raises(ErpDatosInvalidos, match="vigente"):
        erp.crear_orden(OrdenInstalacionIn(prospecto_id=p.id, plan_id=5))  # plan descontinuado
    with pytest.raises(ErpDatosInvalidos):
        erp.crear_prospecto(ProspectoIn(nombre="Ana Torres", telefono="593981112233", plan_id=99))


# ---------- Usuarios, auditoría y autenticación ----------

def test_usuario_actual_y_permisos(erp):
    u = erp.usuario_actual("token-cobrador")
    assert u.rol == "cobrador" and "pagos.aprobar" not in u.permisos
    assert "pagos.aprobar" in erp.usuario_actual("token-admin").permisos
    with pytest.raises(ErpNoAutorizado):
        erp.usuario_actual("token-falso")


def test_auditoria(erp):
    a = erp.auditar(AuditoriaIn(agente="pagos", accion="pago.registrado", entidad="pago", entidad_id=1,
                                detalle={"riesgo": 10}, conversacion="conv-1"), clave_idempotencia="aud-1")
    assert a.id == 1
    assert erp.auditar(AuditoriaIn(agente="pagos", accion="pago.registrado"), clave_idempotencia="aud-1").id == 1


def test_clave_de_api_invalida(app_erp):
    from fastapi.testclient import TestClient

    malo = ClienteErp("http://erp.test", "clave-mala", http=TestClient(app_erp), espera_base=0)
    with pytest.raises(ErpNoAutorizado):
        malo.planes()
    sin_clave = ClienteErp("http://erp.test", "", http=TestClient(app_erp), espera_base=0)
    with pytest.raises(ErpNoAutorizado):
        sin_clave.planes()
