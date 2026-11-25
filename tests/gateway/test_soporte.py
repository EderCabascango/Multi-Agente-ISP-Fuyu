"""Soporte N1: la plataforma impide tickets que no corresponden (servicio suspendido por deuda, incidente masivo)."""

from types import SimpleNamespace

from fuyu.erp.contrato import Incidente, Servicio, Plan
from tests.gateway.conftest import CARLOS, MARIA

TICKET = {"categoria": "sin_servicio", "resumen": "Sin internet desde la mañana, ya reinició el equipo"}


def test_servicio_suspendido_por_deuda_no_abre_ticket_tecnico(gateway):
    gw = gateway("soporte", telefono="593992222222")  # cliente 3: suspendido por deuda (y en zona con incidente)
    gw.ejecutar("identificar_cliente")
    r = gw.ejecutar("crear_ticket", TICKET)
    assert (r.ok, r.codigo) == (False, "suspendido_por_deuda")


def test_ticket_de_facturacion_si_se_permite_aunque_este_suspendido(gateway):
    gw = gateway("soporte", telefono="593992222222")
    gw.ejecutar("identificar_cliente")
    r = gw.ejecutar("crear_ticket", {"categoria": "facturacion", "resumen": "No coincide el valor de mi factura"})
    assert r.ok


def test_incidente_masivo_en_la_zona_evita_el_ticket_duplicado(gateway, erp_mock):
    incidente = Incidente(id=9, zona="Latacunga Centro", descripcion="Corte de fibra troncal", inicio="2026-11-11T12:00:00Z")
    creados = []

    class ErpConIncidente:
        def __getattr__(self, nombre):
            return getattr(erp_mock, nombre)

        def incidentes(self, zona=None):
            return [incidente]

        def crear_ticket(self, *a, **k):
            creados.append(a)

    gw = gateway("soporte", erp=ErpConIncidente())
    gw.ejecutar("identificar_cliente")
    r = gw.ejecutar("crear_ticket", TICKET)
    assert (r.ok, r.codigo) == (False, "incidente_activo") and "Corte de fibra troncal" in r.mensaje
    assert creados == []


def test_sin_incidente_ni_suspension_el_ticket_se_abre(gateway):
    gw = gateway("soporte", telefono=MARIA)
    gw.ejecutar("identificar_cliente")
    assert gw.ejecutar("crear_ticket", TICKET).ok
