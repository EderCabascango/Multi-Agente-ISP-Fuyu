"""Herramientas disponibles y qué agente puede usar cada una.

Reglas de seguridad de este catálogo:
- Los campos que identifican al cliente (`cliente_id`, teléfono, prospecto) NO son argumentos: los fija la
  plataforma desde la conversación. El texto de un cliente nunca puede apuntar a otro cliente.
- Aprobar o rechazar un pago (`decidir_pago`) no existe aquí a propósito: lo decide siempre una persona.
- Las respuestas se reducen a lo que el agente necesita (sin cédula ni dirección del cliente, por ejemplo).
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import Field

from fuyu.erp.cliente import ClienteErp
from fuyu.erp.contrato import (
    CategoriaTicket,
    OrdenInstalacionIn,
    PagoIn,
    PrioridadTicket,
    ProspectoIn,
    TicketIn,
)
from fuyu.gateway.herramienta import Entrada, ErrorHerramienta, Herramienta, SinArgumentos


def _dump(x: Any) -> Any:
    if isinstance(x, list):
        return [_dump(i) for i in x]
    return x.model_dump(mode="json")


# ---------- Identidad ----------

def _identificar_cliente(erp: ClienteErp, _, ctx) -> dict:
    if ctx.contacto is None:
        raise ErrorHerramienta("sin_contacto", "No hay un teléfono con el cual identificar al cliente")
    encontrados = erp.buscar_clientes(telefono=ctx.contacto.telefono)
    if len(encontrados) == 1:
        c = encontrados[0]
        ctx.cliente_id = c.id
        return {"identificado": True, "codigo": c.codigo, "nombre": c.nombre, "estado": c.estado, "zona": c.zona}
    motivo = "no_registrado" if not encontrados else "varios_clientes"
    return {"identificado": False, "motivo": motivo}


# ---------- Consultas del cliente (cliente_id lo fija la plataforma) ----------

def _estado_cuenta(erp: ClienteErp, _, ctx) -> Any:
    return _dump(erp.estado_cuenta(ctx.cliente_id))


def _servicio(erp: ClienteErp, _, ctx) -> Any:
    return _dump(erp.servicio(ctx.cliente_id))


def _incidentes(erp: ClienteErp, _, ctx) -> Any:
    zona = erp.servicio(ctx.cliente_id).zona
    return {"zona": zona, "incidentes": _dump(erp.incidentes(zona)) if zona else []}


# ---------- Pagos ----------

class EntradaDuplicado(Entrada):
    banco: str = Field(min_length=2, max_length=60)
    nro_transaccion: str = Field(min_length=3, max_length=60)


def _pago_duplicado(erp: ClienteErp, e: EntradaDuplicado, ctx) -> dict:
    """No devuelve pagos de otros clientes: solo si ya existe y si es de este cliente."""
    previos = erp.buscar_pagos(banco=e.banco, nro_transaccion=e.nro_transaccion)
    if not previos:
        return {"duplicado": False}
    return {
        "duplicado": True,
        "es_de_este_cliente": any(p.cliente_id == ctx.cliente_id for p in previos),
        "estados": sorted({p.estado for p in previos}),
    }


class EntradaRegistrarPago(Entrada):
    monto: Decimal = Field(gt=0)
    fecha_pago: date
    banco: str = Field(min_length=2, max_length=60)
    nro_transaccion: str = Field(min_length=3, max_length=60)
    cuenta_destino: str | None = Field(default=None, max_length=60)
    titular: str | None = Field(default=None, max_length=120)
    hash_imagen: str | None = Field(default=None, max_length=64)
    riesgo: int = Field(default=0, ge=0, le=100)
    validaciones: dict[str, Any] = Field(default_factory=dict)


def _registrar_pago(erp: ClienteErp, e: EntradaRegistrarPago, ctx) -> Any:
    pago = PagoIn(cliente_id=ctx.cliente_id, origen="whatsapp", **e.model_dump())
    return _dump(erp.registrar_pago(pago, clave_idempotencia=ctx.clave_idempotencia))


# ---------- Soporte ----------

class EntradaTicket(Entrada):
    categoria: CategoriaTicket
    prioridad: PrioridadTicket = "media"
    resumen: str = Field(min_length=5, max_length=2000, description="Diagnóstico y pasos ya intentados con el cliente")


def _crear_ticket(erp: ClienteErp, e: EntradaTicket, ctx) -> Any:
    ticket = TicketIn(cliente_id=ctx.cliente_id, origen="whatsapp", **e.model_dump())
    return _dump(erp.crear_ticket(ticket, clave_idempotencia=ctx.clave_idempotencia))


class EntradaVerTicket(Entrada):
    ticket_id: int


def _ver_ticket(erp: ClienteErp, e: EntradaVerTicket, ctx) -> Any:
    t = erp.ver_ticket(e.ticket_id)
    if t.cliente_id != ctx.cliente_id:  # el ticket de otra persona no se revela, ni siquiera que existe
        raise ErrorHerramienta("no_encontrado", "Ese ticket no existe")
    return _dump(t)


# ---------- Ventas ----------

def _planes(erp: ClienteErp, _, ctx) -> Any:
    return _dump([p for p in erp.planes() if p.vigente])


class EntradaCobertura(Entrada):
    latitud: float | None = Field(default=None, ge=-90, le=90)
    longitud: float | None = Field(default=None, ge=-180, le=180)
    sector: str | None = Field(default=None, max_length=120)


def _cobertura(erp: ClienteErp, e: EntradaCobertura, ctx) -> Any:
    if (e.latitud is None) != (e.longitud is None):
        raise ErrorHerramienta("argumentos_invalidos", "Indique latitud y longitud juntas")
    if e.latitud is None and not e.sector:
        raise ErrorHerramienta("argumentos_invalidos", "Indique la ubicación (latitud y longitud) o el sector")
    return _dump(erp.cobertura(latitud=e.latitud, longitud=e.longitud, sector=e.sector))


class EntradaProspecto(Entrada):
    nombre: str = Field(min_length=2, max_length=120)
    cedula: str | None = Field(default=None, max_length=20)
    direccion: str | None = Field(default=None, max_length=200)
    referencia: str | None = Field(default=None, max_length=200)
    latitud: float | None = Field(default=None, ge=-90, le=90)
    longitud: float | None = Field(default=None, ge=-180, le=180)
    plan_id: int | None = None


def _crear_prospecto(erp: ClienteErp, e: EntradaProspecto, ctx) -> Any:
    if ctx.contacto is None:
        raise ErrorHerramienta("sin_contacto", "No hay un teléfono para registrar al prospecto")
    prospecto = ProspectoIn(telefono=ctx.contacto.telefono, **e.model_dump())
    creado = erp.crear_prospecto(prospecto, clave_idempotencia=ctx.clave_idempotencia)
    ctx.prospecto_id = creado.id
    return _dump(creado)


class EntradaOrden(Entrada):
    plan_id: int
    observaciones: str | None = Field(default=None, max_length=500)
    fecha_visita: datetime | None = Field(default=None, description="Solo si ya se acordó con el cliente")


def _crear_orden(erp: ClienteErp, e: EntradaOrden, ctx) -> Any:
    if ctx.prospecto_id is None:
        raise ErrorHerramienta("prospecto_no_registrado", "Primero registre al prospecto con crear_prospecto")
    orden = OrdenInstalacionIn(prospecto_id=ctx.prospecto_id, **e.model_dump())
    return _dump(erp.crear_orden(orden, clave_idempotencia=ctx.clave_idempotencia))


def _h(nombre, descripcion, entrada, agentes, ejecutar, **kw) -> Herramienta:
    return Herramienta(nombre, descripcion, entrada, frozenset(agentes), ejecutar, **kw)


CATALOGO: dict[str, Herramienta] = {
    h.nombre: h
    for h in [
        _h("identificar_cliente",
           "Busca al cliente por el número de WhatsApp desde el que escribe. Es el primer paso antes de consultar su cuenta.",
           SinArgumentos, ["pagos", "soporte"], _identificar_cliente),
        _h("consultar_estado_cuenta",
           "Deuda, facturas pendientes, días de mora y último pago del cliente identificado.",
           SinArgumentos, ["pagos", "soporte"], _estado_cuenta, requiere_cliente=True),
        _h("consultar_servicio",
           "Plan, estado del servicio (activo, suspendido por deuda, etc.) y zona del cliente identificado.",
           SinArgumentos, ["pagos", "soporte"], _servicio, requiere_cliente=True),
        _h("verificar_pago_duplicado",
           "Indica si un comprobante (banco + número de transacción) ya fue registrado antes.",
           EntradaDuplicado, ["pagos"], _pago_duplicado, requiere_cliente=True),
        _h("registrar_pago",
           "Registra un pago reportado por el cliente. Queda pendiente de validación por una persona; "
           "nunca se aprueba automáticamente.",
           EntradaRegistrarPago, ["pagos"], _registrar_pago, escribe=True, requiere_cliente=True),
        _h("consultar_incidentes",
           "Incidentes o cortes masivos activos en la zona del cliente identificado.",
           SinArgumentos, ["soporte"], _incidentes, requiere_cliente=True),
        _h("crear_ticket",
           "Abre un ticket de soporte para el cliente identificado, con el diagnóstico hecho.",
           EntradaTicket, ["soporte"], _crear_ticket, escribe=True, requiere_cliente=True),
        _h("consultar_ticket",
           "Estado de un ticket del cliente identificado.",
           EntradaVerTicket, ["soporte"], _ver_ticket, requiere_cliente=True),
        _h("listar_planes",
           "Planes de internet vigentes con velocidad y precio mensual.",
           SinArgumentos, ["ventas"], _planes),
        _h("consultar_cobertura",
           "Si hay cobertura en una ubicación (latitud y longitud) o sector, y qué planes se pueden ofrecer.",
           EntradaCobertura, ["ventas"], _cobertura),
        _h("crear_prospecto",
           "Registra en el ERP a la persona interesada en contratar. El teléfono es el de la conversación.",
           EntradaProspecto, ["ventas"], _crear_prospecto, escribe=True),
        _h("crear_orden_instalacion",
           "Crea la orden de instalación del prospecto registrado en esta conversación.",
           EntradaOrden, ["ventas"], _crear_orden, escribe=True),
    ]
}
