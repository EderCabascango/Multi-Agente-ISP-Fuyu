"""Herramientas disponibles y qué agente puede usar cada una.

Reglas de seguridad de este catálogo:
- El número de WhatsApp es el canal, no la identidad. El cliente sobre el que se actúa (`cliente_id`) NO es un argumento:
  lo fija la plataforma solo después de verificar a quien escribe con la cédula (nivel básico) y, para saldos, con un
  código de un solo uso (nivel fuerte). Cada herramienta declara el nivel mínimo que exige.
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
from fuyu.identidad import servicio as identidad


def _dump(x: Any) -> Any:
    if isinstance(x, list):
        return [_dump(i) for i in x]
    return x.model_dump(mode="json")


# ---------- Verificación de quien escribe ----------

class EntradaCedula(Entrada):
    cedula: str = Field(min_length=5, max_length=20, description="Cédula (10 dígitos) o RUC (13) del TITULAR del servicio")
    nombre_de_quien_escribe: str | None = Field(default=None, max_length=120,
                                                description="Solo si lo dijo por su cuenta; no se pregunta")
    relacion: str | None = Field(default=None, max_length=60,
                                 description="Solo si lo dijo por su cuenta (hijo, esposa, vecino...); no se pregunta")


def _verificar_cedula(erp: ClienteErp, e: EntradaCedula, ctx) -> dict:
    """Nivel básico. Siempre la misma respuesta si el dato no sirve: no se revela si un cliente existe."""
    if ctx.contacto is None:
        raise ErrorHerramienta("sin_contacto", "No hay un contacto con el cual verificar")
    ahora, s = ctx.reloj(), get_settings()
    r = identidad.verificar_cedula(ctx.db, ctx.tenant, ctx.contacto, erp, e.cedula, ahora=ahora, s=s,
                                   quien=e.nombre_de_quien_escribe, relacion=e.relacion)
    if r.estado == "bloqueado":
        raise ErrorHerramienta("verificacion_bloqueada", "Por seguridad no se aceptan más intentos desde este número por un "
                               "rato. Dígaselo con amabilidad y ofrezca que lo atienda una persona (pasar_a_humano).")
    if r.estado == "no_verificado":
        raise ErrorHerramienta("no_verificado", "No se pudo verificar con ese dato. No diga si el cliente existe o no ni "
                               "dé pistas: pídale que revise la cédula del titular del servicio e inténtelo de nuevo.")
    ctx.cliente_id, ctx.verificacion = r.cliente.id, r.verificacion
    ctx.nivel = identidad.nivel_de(r.verificacion, ahora, s)
    datos = {"verificado": True, "nivel": ctx.nivel, "titular": identidad.primer_nombre(r.cliente.nombre),
             "el_numero_es_el_registrado": r.verificacion.coincide_numero,
             "nota": "Cédula verificada. Para saldos y deudas todavía falta el código: NO se ha enviado ninguno; para enviarlo llame "
                     "solicitar_codigo y solo entonces diga que se envió. NO diga ni insinúe saldos, "
                     "deudas, montos ni meses mientras tanto."}
    if ctx.al_verificar and (siguiente := ctx.al_verificar()):
        datos["comprobante_pendiente"] = siguiente
    return datos


def _solicitar_codigo(erp: ClienteErp, _, ctx) -> dict:
    if ctx.whatsapp is None or ctx.contacto is None or ctx.verificacion is None:
        raise ErrorHerramienta("sin_canal", "No se puede enviar el código en esta conversación")
    s = get_settings()
    r = identidad.enviar_codigo(ctx.db, ctx.tenant, ctx.contacto, ctx.verificacion, erp, ctx.whatsapp, ahora=ctx.reloj(), s=s)
    if r.estado == "enviado":
        return {"enviado": True, "nota": f"Se envió un código de 6 dígitos al WhatsApp registrado del titular (puede ser otro "
                                         f"número). Pídale que lo escriba aquí; vale {s.verif_codigo_vigencia_min} minutos. "
                                         "Nunca lo pida por otro medio ni lo repita."}
    texto = {
        "sin_telefono": "El cliente no tiene un teléfono registrado para enviarle el código. Pase con una persona (pasar_a_humano).",
        "sin_plantilla": "Ahora no se puede enviar el código (el titular no ha escrito en las últimas 24 h y el ISP aún no tiene "
                         "la plantilla de Meta). Con la verificación básica sigue pudiendo registrar pagos y tickets; "
                         "para saldos pase con una persona.",
        "muy_pronto": "Ya se envió un código hace un momento: pídale que lo revise y espere un minuto antes de pedir otro.",
        "error_envio": "No se pudo enviar el código ahora. Dígaselo e inténtelo de nuevo en un momento.",
    }[r.estado]
    raise ErrorHerramienta(f"codigo_{r.estado}", texto)


class EntradaCodigo(Entrada):
    codigo: str = Field(min_length=6, max_length=10, description="El código de 6 dígitos que recibió el titular")


def _confirmar_codigo(_, e: EntradaCodigo, ctx) -> dict:
    if ctx.verificacion is None:
        raise ErrorHerramienta("sin_canal", "Primero verifique la cédula del titular")
    r = identidad.confirmar_codigo(ctx.db, ctx.verificacion, e.codigo, ahora=ctx.reloj(), s=get_settings())
    if r == "ok":
        ctx.nivel = identidad.FUERTE
        return {"verificado": True, "nivel": "fuerte", "nota": "Ya puede consultar y explicar el estado de cuenta del titular."}
    raise ErrorHerramienta(f"codigo_{r}", {
        "incorrecto": "El código no coincide. Pídale que lo revise (quedan pocos intentos).",
        "expirado": "El código venció. Ofrezca enviar uno nuevo (solicitar_codigo).",
        "agotado": "Se agotaron los intentos con ese código. Si quiere, envíe uno nuevo (solicitar_codigo).",
        "sin_codigo": "No hay un código pendiente. Ofrezca enviarlo (solicitar_codigo).",
    }[r])


def _quien_reporta(ctx) -> dict:
    """Quién reportó y qué dijo ser: viaja con el pago o el ticket para que cobranza y soporte lo vean."""
    if ctx.verificacion is None or ctx.contacto is None:
        return {}
    return identidad.quien_escribe(ctx.verificacion, ctx.contacto, ctx.nivel)


# ---------- Consultas del cliente (cliente_id lo fija la plataforma) ----------

def _estado_cuenta(erp: ClienteErp, _, ctx) -> Any:
    return _dump(erp.estado_cuenta(ctx.cliente_id))


def _servicio(erp: ClienteErp, _, ctx) -> Any:
    """Solo lo que el agente necesita para orientar: nada de IP, equipo ni desde cuándo está suspendido."""
    sv = erp.servicio(ctx.cliente_id)
    return {"plan": sv.plan.nombre, "estado": sv.estado, "zona": sv.zona}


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
                  validaciones={"sin_comprobante": True, "quien_reporta": _quien_reporta(ctx)}, **e.model_dump())
    return _dump(erp.registrar_pago(pago, clave_idempotencia=ctx.clave_idempotencia))


class EntradaConfirmarComprobante(Entrada):
    cliente_confirmo: Literal[True] = Field(description="Solo true si el cliente confirmó que los datos son correctos")


def _registrar_comprobante(erp: ClienteErp, e: EntradaConfirmarComprobante, ctx) -> Any:
    """Registra el comprobante que la plataforma ya leyó y validó; el modelo no puede cambiar sus datos ni su riesgo."""
    if not ctx.pago_pendiente:
        raise ErrorHerramienta("sin_comprobante", "No hay un comprobante pendiente de confirmar")
    datos = {**ctx.pago_pendiente, "validaciones": {**ctx.pago_pendiente.get("validaciones", {}), "quien_reporta": _quien_reporta(ctx)}}
    pago = PagoIn(cliente_id=ctx.cliente_id, **datos)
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
    quien = _quien_reporta(ctx)
    firma = (f"\n[Reportado por WhatsApp {quien['telefono_origen']}; dice ser: {quien['relacion_declarada'] or 'sin indicar'}"
             f"{' (' + quien['nombre_declarado'] + ')' if quien.get('nombre_declarado') else ''}; verificación {quien['nivel_verificacion']}]"
             ) if quien else ""
    datos = e.model_dump()
    datos["resumen"] = datos["resumen"][:2000 - len(firma)] + firma
    ticket = TicketIn(cliente_id=ctx.cliente_id, origen="whatsapp", **datos)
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
        _h("verificar_cedula",
           "Verifica con la cédula (o RUC) del TITULAR a quien escribe, que puede ser otra persona (un familiar). Es lo que se "
           "necesita cuando el número no es el registrado, y siempre antes de hablar de saldos. Nunca revela si un cliente existe.",
           EntradaCedula, ["pagos", "soporte"], _verificar_cedula),
        _h("solicitar_codigo",
           "Envía un código de 6 dígitos al WhatsApp REGISTRADO del titular. Exige haber verificado la cédula. Solo para saldos y deudas.",
           SinArgumentos, ["pagos", "soporte"], _solicitar_codigo, requiere_cliente=True, nivel_minimo="basica"),
        _h("confirmar_codigo",
           "Comprueba el código de 6 dígitos que el titular recibió. Con él se puede hablar de saldos y deudas.",
           EntradaCodigo, ["pagos", "soporte"], _confirmar_codigo, usa_erp=False, requiere_cliente=True, nivel_minimo="basica"),
        _h("consultar_estado_cuenta",
           "Deuda, facturas pendientes, días de mora y último pago del titular. EXIGE verificación fuerte (código).",
           SinArgumentos, ["pagos", "soporte"], _estado_cuenta, requiere_cliente=True, nivel_minimo="fuerte"),
        _h("consultar_servicio",
           "Plan, estado del servicio (activo, suspendido por deuda, etc.) y zona del titular, sin datos financieros.",
           SinArgumentos, ["pagos", "soporte"], _servicio, requiere_cliente=True, nivel_minimo="numero"),
        _h("verificar_pago_duplicado",
           "Indica si un comprobante (banco + número de transacción) ya fue registrado antes.",
           EntradaDuplicado, ["pagos"], _pago_duplicado, requiere_cliente=True, nivel_minimo="numero"),
        _h("registrar_pago",
           "Registra un pago que el cliente reportó solo con texto (sin imagen del comprobante). Queda pendiente de "
           "validación por una persona; nunca se aprueba automáticamente.",
           EntradaRegistrarPago, ["pagos"], _registrar_pago, escribe=True, requiere_cliente=True, nivel_minimo="numero"),
        _h("registrar_comprobante",
           "Registra el comprobante de pago (imagen) que el cliente envió y que ya fue leído y validado. Úsala solo "
           "después de que el cliente confirme los datos. Queda pendiente de validación por una persona.",
           EntradaConfirmarComprobante, ["pagos"], _registrar_comprobante, escribe=True, requiere_cliente=True,
           nivel_minimo="numero"),
        _h("consultar_incidentes",
           "Incidentes o cortes masivos activos en la zona del cliente identificado.",
           SinArgumentos, ["soporte"], _incidentes, requiere_cliente=True, nivel_minimo="numero"),
        _h("crear_ticket",
           "Abre un ticket de soporte para el cliente identificado, con el diagnóstico hecho.",
           EntradaTicket, ["soporte"], _crear_ticket, escribe=True, requiere_cliente=True, nivel_minimo="numero"),
        _h("consultar_ticket",
           "Estado de un ticket del cliente identificado.",
           EntradaVerTicket, ["soporte"], _ver_ticket, requiere_cliente=True, nivel_minimo="numero"),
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
