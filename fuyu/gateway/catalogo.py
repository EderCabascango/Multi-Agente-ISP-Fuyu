"""Herramientas disponibles y qué agente puede usar cada una.

Reglas de seguridad de este catálogo:
- Los campos que identifican al cliente (`cliente_id`, teléfono, prospecto) NO son argumentos: los fija la
  plataforma desde la conversación. El texto de un cliente nunca puede apuntar a otro cliente.
- Aprobar o rechazar un pago (`decidir_pago`) no existe aquí a propósito: lo decide siempre una persona.
- Las respuestas se reducen a lo que el agente necesita (sin cédula ni dirección del cliente, por ejemplo).
"""

import hashlib
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import Field

from sqlalchemy import select

from fuyu.canales.whatsapp.modelos import Mensaje
from fuyu.conocimiento.busqueda import buscar
from fuyu.nucleo.contactos import buscar_contacto
from fuyu.nucleo.telefonos import TelefonoInvalido
from fuyu.erp.cliente import ClienteErp
from fuyu.erp.contrato import (
    CategoriaTicket,
    OrdenInstalacionIn,
    PagoIn,
    PrioridadTicket,
    ProspectoIn,
    TicketIn,
)
from fuyu.nucleo.config import get_settings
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


# Un pago reportado solo con texto no se puede verificar: la plataforma le pone un riesgo medio fijo y lo marca;
# el modelo no decide su propio puntaje de riesgo.
RIESGO_SIN_COMPROBANTE = 50


def _registrar_pago(erp: ClienteErp, e: EntradaRegistrarPago, ctx) -> Any:
    pago = PagoIn(cliente_id=ctx.cliente_id, origen="whatsapp", riesgo=RIESGO_SIN_COMPROBANTE,
                  validaciones={"sin_comprobante": True}, **e.model_dump())
    return _dump(erp.registrar_pago(pago, clave_idempotencia=ctx.clave_idempotencia))


class EntradaConfirmarComprobante(Entrada):
    cliente_confirmo: Literal[True] = Field(description="Solo true si el cliente confirmó que los datos son correctos")


def _registrar_comprobante(erp: ClienteErp, e: EntradaConfirmarComprobante, ctx) -> Any:
    """Registra el comprobante que la plataforma ya leyó y validó; el modelo no puede cambiar sus datos ni su riesgo."""
    if not ctx.pago_pendiente:
        raise ErrorHerramienta("sin_comprobante", "No hay un comprobante pendiente de confirmar")
    pago = PagoIn(cliente_id=ctx.cliente_id, **ctx.pago_pendiente)
    # Misma imagen/transacción = mismo pago, aunque se repita la llamada otro día.
    clave = hashlib.sha256(f"{ctx.tenant.id}|{pago.banco}|{pago.nro_transaccion}".encode()).hexdigest()
    creado = erp.registrar_pago(pago, clave_idempotencia=clave)
    if ctx.al_registrar:
        ctx.al_registrar(creado.id)
    ctx.pago_pendiente = None
    return _dump(creado)


# ---------- Soporte ----------

class EntradaTicket(Entrada):
    categoria: CategoriaTicket
    prioridad: PrioridadTicket = "media"
    resumen: str = Field(min_length=5, max_length=2000, description="Diagnóstico y pasos ya intentados con el cliente")


# Categorías de falla técnica: si el servicio está suspendido por deuda, o hay un incidente masivo en la zona, abrir un
# ticket sería un error o un duplicado (§4.4 del documento técnico). La plataforma lo impide aunque el modelo insista.
_TECNICAS = {"sin_servicio", "lentitud", "intermitencia", "wifi", "equipo"}


def _crear_ticket(erp: ClienteErp, e: EntradaTicket, ctx) -> Any:
    if e.categoria in _TECNICAS:
        servicio = erp.servicio(ctx.cliente_id)
        if servicio.estado == "suspendido_por_deuda":
            raise ErrorHerramienta("suspendido_por_deuda", "El servicio está suspendido por deuda: no es una falla técnica. "
                                   "Explíquele eso al cliente y ofrezca ver su deuda.")
        if servicio.zona:
            activos = erp.incidentes(servicio.zona)
            if activos:
                raise ErrorHerramienta("incidente_activo", f"Ya hay un incidente en su zona ({activos[0].descripcion}). "
                                       "Infórmele al cliente y no abra un ticket duplicado.")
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


class EntradaHorarios(Entrada):
    zona: str = Field(min_length=2, max_length=80, description="La zona que devolvió consultar_cobertura")
    desde: date | None = Field(default=None, description="Primer día a considerar (por defecto, mañana)")


def _horarios(erp: ClienteErp, e: EntradaHorarios, ctx) -> Any:
    return _dump(erp.horarios_instalacion(e.zona, e.desde))


def _crear_orden(erp: ClienteErp, e: EntradaOrden, ctx) -> Any:
    if ctx.prospecto_id is None:
        raise ErrorHerramienta("prospecto_no_registrado", "Primero registre al prospecto con crear_prospecto")
    plan = next((p for p in erp.planes() if p.id == e.plan_id and p.vigente), None)
    if plan is None:
        raise ErrorHerramienta("plan_no_vigente", "Ese plan no existe o ya no está vigente: ofrezca uno de listar_planes")
    if plan.tipo == "empresa":  # los planes empresariales se negocian con una persona (§5.3 del documento técnico)
        raise ErrorHerramienta("requiere_humano", "Los planes empresariales los cierra una persona del equipo: "
                               "use pasar_a_humano con el motivo")
    orden = OrdenInstalacionIn(prospecto_id=ctx.prospecto_id, **e.model_dump())
    creada = erp.crear_orden(orden, clave_idempotencia=ctx.clave_idempotencia)
    if ctx.contacto is not None:
        ctx.contacto.ventas_orden_en = datetime.now().astimezone()  # ya no necesita seguimiento
    return _dump(creada)


# ---------- Base de conocimiento ----------

class EntradaConsulta(Entrada):
    consulta: str = Field(min_length=3, max_length=300, description="Qué se quiere saber, en lenguaje natural")


def _buscar_conocimiento(_, e: EntradaConsulta, ctx) -> dict:
    """Políticas, planes, promociones y procedimientos del ISP. Nunca para saldos ni estados (eso va por el ERP)."""
    if ctx.embeber is None:
        raise ErrorHerramienta("conocimiento_no_disponible", "La base de conocimiento no está disponible ahora")
    pasajes = buscar(ctx.db, ctx.tenant.id, e.consulta, ctx.embeber, umbral=get_settings().conocimiento_umbral)
    if not pasajes:
        return {"encontrado": False,
                "nota": "No hay información sobre eso en los documentos del ISP. No lo inventes: dilo y ofrece una persona."}
    ctx.fuentes += [{"tipo": "documento", "cita": p.cita()} for p in pasajes]
    return {"encontrado": True, "pasajes": [{"fuente": p.cita(), "texto": p.texto} for p in pasajes]}


# ---------- Asistente interno (personal del ISP): el cliente lo elige quien pregunta, no la conversación ----------

class EntradaBuscarCliente(Entrada):
    nombre: str | None = Field(default=None, min_length=2, max_length=120)
    cedula: str | None = Field(default=None, min_length=5, max_length=20)
    telefono: str | None = Field(default=None, min_length=7, max_length=20)


def _buscar_cliente(erp: ClienteErp, e: EntradaBuscarCliente, ctx) -> Any:
    if not (e.nombre or e.cedula or e.telefono):
        raise ErrorHerramienta("argumentos_invalidos", "Indique nombre, cédula o teléfono")
    r = erp.buscar_clientes(telefono=e.telefono, cedula=e.cedula, nombre=e.nombre)
    ctx.fuentes += [{"tipo": "erp", "registro": f"cliente {c.codigo}", "consulta": "búsqueda de clientes"} for c in r]
    return {"clientes": _dump(r), "varios": len(r) > 1,
            "nota": "Hay varios con ese nombre: pida la cédula o el código para desambiguar." if len(r) > 1 else None}


class EntradaClienteId(Entrada):
    cliente_id: int = Field(description="El id que devolvió buscar_cliente")


def _de_cliente(consulta: str, leer):
    def ejecutar(erp: ClienteErp, e: EntradaClienteId, ctx) -> Any:
        ctx.fuentes.append({"tipo": "erp", "registro": f"cliente id {e.cliente_id}", "consulta": consulta})
        return _dump(leer(erp, e.cliente_id))
    return ejecutar


class EntradaTicketId(Entrada):
    ticket_id: int


def _ticket_de_personal(erp: ClienteErp, e: EntradaTicketId, ctx) -> Any:
    ctx.fuentes.append({"tipo": "erp", "registro": f"ticket {e.ticket_id}", "consulta": "ticket"})
    return _dump(erp.ver_ticket(e.ticket_id))


MENSAJES_DE_CONVERSACION = 10


def _conversacion_cliente(erp: ClienteErp, e: EntradaClienteId, ctx) -> Any:
    """Los últimos mensajes que ese cliente intercambió con el asistente por WhatsApp (si ha escrito)."""
    cliente = erp.cliente(e.cliente_id)
    mensajes: list[dict] = []
    for tel in cliente.telefonos:
        try:
            contacto = buscar_contacto(ctx.db, ctx.tenant.id, tel)
        except TelefonoInvalido:
            continue
        if contacto is None:
            continue
        filas = ctx.db.scalars(select(Mensaje).where(Mensaje.tenant_id == ctx.tenant.id, Mensaje.contacto_id == contacto.id,
                                                    Mensaje.texto.is_not(None)).order_by(Mensaje.id.desc())
                               .limit(MENSAJES_DE_CONVERSACION)).all()
        mensajes += [{"de": "cliente" if m.direccion == "entrante" else "asistente", "texto": m.texto,
                      "cuando": m.creado.isoformat()} for m in reversed(filas)]
    ctx.fuentes.append({"tipo": "conversacion", "registro": f"cliente id {e.cliente_id}", "consulta": "mensajes de WhatsApp"})
    if not mensajes:
        return {"mensajes": [], "nota": "Este cliente no ha escrito por WhatsApp al asistente."}
    return {"mensajes": mensajes}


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
           "Registra un pago que el cliente reportó solo con texto (sin imagen del comprobante). Queda pendiente de "
           "validación por una persona; nunca se aprueba automáticamente.",
           EntradaRegistrarPago, ["pagos"], _registrar_pago, escribe=True, requiere_cliente=True),
        _h("registrar_comprobante",
           "Registra el comprobante de pago (imagen) que el cliente envió y que ya fue leído y validado. Úsala solo "
           "después de que el cliente confirme los datos. Queda pendiente de validación por una persona.",
           EntradaConfirmarComprobante, ["pagos"], _registrar_comprobante, escribe=True, requiere_cliente=True),
        _h("consultar_incidentes",
           "Incidentes o cortes masivos activos en la zona del cliente identificado.",
           SinArgumentos, ["soporte"], _incidentes, requiere_cliente=True),
        _h("crear_ticket",
           "Abre un ticket de soporte para el cliente identificado, con el diagnóstico hecho.",
           EntradaTicket, ["soporte"], _crear_ticket, escribe=True, requiere_cliente=True),
        _h("consultar_ticket",
           "Estado de un ticket del cliente identificado.",
           EntradaVerTicket, ["soporte"], _ver_ticket, requiere_cliente=True),
        _h("buscar_conocimiento",
           "Busca en los documentos del ISP (políticas de cortes y cobranza, planes y promociones vigentes, guías técnicas). "
           "Úsala para textos y procedimientos; para saldos, facturas o estado del servicio usa las herramientas del ERP. "
           "Cita la fuente que devuelve.",
           EntradaConsulta, ["soporte", "ventas", "pagos", "asistente"], _buscar_conocimiento, usa_erp=False,
           externos=("texto",)),
        _h("listar_planes",
           "Planes de internet vigentes con velocidad y precio mensual.",
           SinArgumentos, ["ventas", "asistente"], _planes),
        _h("buscar_cliente",
           "Busca clientes por nombre, cédula o teléfono. Puede devolver varios homónimos.",
           EntradaBuscarCliente, ["asistente"], _buscar_cliente, permiso="clientes.leer", externos=("nombre", "direccion")),
        _h("estado_cuenta_cliente",
           "Deuda, facturas pendientes, días de mora y último pago de un cliente.",
           EntradaClienteId, ["asistente"], _de_cliente("estado de cuenta", lambda erp, i: erp.estado_cuenta(i)),
           permiso="estado_cuenta.leer"),
        _h("pagos_cliente",
           "Pagos reportados y su estado (pendiente de validación, aprobado, rechazado) de un cliente.",
           EntradaClienteId, ["asistente"], _de_cliente("pagos", lambda erp, i: erp.buscar_pagos(cliente_id=i)),
           permiso="estado_cuenta.leer", externos=("motivo_rechazo", "titular")),
        _h("ticket_por_numero",
           "Un ticket de soporte por su número: categoría, estado, técnico y el resumen que quedó escrito.",
           EntradaTicketId, ["asistente"], _ticket_de_personal, permiso="clientes.leer", externos=("resumen",)),
        _h("conversacion_cliente",
           "Los últimos mensajes que un cliente intercambió por WhatsApp con el asistente (lo que él escribió y lo que se le respondió).",
           EntradaClienteId, ["asistente"], _conversacion_cliente, permiso="clientes.leer", externos=("texto",)),
        _h("servicio_cliente",
           "Plan, estado del servicio, IP, ONU y caja NAP de un cliente (información de red).",
           EntradaClienteId, ["asistente"], _de_cliente("servicio", lambda erp, i: erp.servicio(i)), permiso="red.leer"),
        _h("consultar_cobertura",
           "Si hay cobertura en una ubicación (latitud y longitud) o sector, y qué planes se pueden ofrecer.",
           EntradaCobertura, ["ventas"], _cobertura),
        _h("consultar_horarios_instalacion",
           "Horarios disponibles para la visita de instalación en una zona con cobertura. Ofrezca máximo tres al cliente.",
           EntradaHorarios, ["ventas"], _horarios),
        _h("crear_prospecto",
           "Registra en el ERP a la persona interesada en contratar. El teléfono es el de la conversación.",
           EntradaProspecto, ["ventas"], _crear_prospecto, escribe=True),
        _h("crear_orden_instalacion",
           "Crea la orden de instalación del prospecto registrado en esta conversación. Con `fecha_visita` (uno de los "
           "horarios ofrecidos y elegido por el cliente) queda agendada.",
           EntradaOrden, ["ventas"], _crear_orden, escribe=True),
    ]
}
