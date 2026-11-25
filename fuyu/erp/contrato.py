"""Contrato de integración ERP ↔ agentes (§2.3 del documento técnico).

Es la fuente de verdad de lo que el ERP debe exponer. De aquí salen:
  - el ERP simulado (fuyu/erp/mock), que lo implementa de referencia,
  - el cliente HTTP (fuyu/erp/cliente.py), que lo consume,
  - docs/contrato-erp.openapi.json, el documento que se entrega al equipo del ERP.

Reglas generales: fechas en ISO 8601 con zona; montos en USD con 2 decimales; ids como enteros;
textos en español. El ERP resuelve el ISP (tenant) a partir de la clave de API.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer

Dinero = Annotated[Decimal, PlainSerializer(lambda d: float(d), return_type=float, when_used="json")]


class _Modelo(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------- Clientes ----------

EstadoCliente = Literal["activo", "suspendido", "retirado"]


class ClienteResumen(_Modelo):
    id: int
    codigo: str = Field(description="Código visible para el personal, p. ej. C-0042")
    nombre: str
    cedula: str | None = None
    telefonos: list[str] = Field(description="Formato WhatsApp: 593982892471 (sin '+')")
    direccion: str | None = None
    zona: str | None = Field(default=None, description="Zona o sector, para detectar incidentes masivos")
    estado: EstadoCliente


# ---------- Estado de cuenta ----------

EstadoFactura = Literal["pendiente", "vencida", "pagada"]


class Factura(_Modelo):
    id: int
    numero: str
    periodo: str = Field(description="YYYY-MM")
    emision: date
    vencimiento: date
    monto: Dinero
    saldo: Dinero = Field(description="Lo que aún se debe de esta factura")
    estado: EstadoFactura


class UltimoPago(_Modelo):
    fecha: date
    monto: Dinero


class EstadoCuenta(_Modelo):
    cliente_id: int
    deuda_total: Dinero
    facturas_pendientes: list[Factura] = Field(description="Pendientes y vencidas, de la más antigua a la más reciente")
    dias_mora: int = Field(ge=0, description="Días desde el vencimiento de la factura impaga más antigua; 0 si está al día")
    proximo_vencimiento: date | None = None
    ultimo_pago: UltimoPago | None = None


# ---------- Servicio ----------

EstadoServicio = Literal["activo", "suspendido_por_deuda", "suspendido_tecnico", "cortado"]
TipoPlan = Literal["hogar", "empresa"]


class Plan(_Modelo):
    id: int
    nombre: str
    velocidad_mbps: int
    precio_mensual: Dinero
    tipo: TipoPlan
    vigente: bool = True
    descripcion: str | None = None


class Servicio(_Modelo):
    cliente_id: int
    plan: Plan
    estado: EstadoServicio
    zona: str | None = None
    ip: str | None = None
    onu_serial: str | None = None
    nap: str | None = Field(default=None, description="Caja NAP a la que está conectado")
    suspendido_desde: datetime | None = None


# ---------- Cobertura ----------

class Cobertura(_Modelo):
    hay_cobertura: bool
    zona: str | None = None
    nap_cercana: str | None = None
    distancia_m: int | None = Field(default=None, description="Distancia a la NAP más cercana con puertos libres")
    planes_ids: list[int] = Field(default_factory=list, description="Planes que se pueden ofrecer en esa ubicación")
    observacion: str | None = None


# ---------- Pagos ----------

EstadoPago = Literal["pendiente_validacion", "aprobado", "rechazado"]


class PagoIn(BaseModel):
    """Pago reportado por el cliente (p. ej. por WhatsApp). Siempre nace pendiente_validacion."""

    cliente_id: int
    monto: Dinero = Field(gt=0)
    fecha_pago: date
    banco: str = Field(min_length=2, max_length=60)
    nro_transaccion: str = Field(min_length=3, max_length=60)
    cuenta_destino: str | None = Field(default=None, max_length=60)
    titular: str | None = Field(default=None, max_length=120)
    hash_imagen: str | None = Field(default=None, max_length=64, description="Hash perceptual del comprobante")
    riesgo: int = Field(default=0, ge=0, le=100, description="Puntaje antifraude calculado por el agente")
    validaciones: dict[str, Any] = Field(default_factory=dict, description="Resultado de cada validación (auditoría)")
    origen: Literal["whatsapp", "web", "manual"] = "whatsapp"


class Pago(_Modelo):
    id: int
    cliente_id: int
    monto: Dinero
    fecha_pago: date
    banco: str
    nro_transaccion: str
    cuenta_destino: str | None = None
    titular: str | None = None
    hash_imagen: str | None = None
    riesgo: int = 0
    validaciones: dict[str, Any] = Field(default_factory=dict)
    origen: str = "whatsapp"
    estado: EstadoPago
    motivo_rechazo: str | None = None
    decidido_por: str | None = None
    creado: datetime


class DecisionPago(BaseModel):
    accion: Literal["aprobar", "rechazar"]
    motivo: str | None = Field(default=None, max_length=300, description="Obligatorio al rechazar")
    usuario: str = Field(min_length=2, max_length=80, description="Quién decide (personal de cobranza)")


# ---------- Tickets e incidentes ----------

CategoriaTicket = Literal["sin_servicio", "lentitud", "intermitencia", "wifi", "equipo", "facturacion", "otro"]
PrioridadTicket = Literal["baja", "media", "alta"]
EstadoTicket = Literal["abierto", "en_proceso", "cerrado"]


class TicketIn(BaseModel):
    cliente_id: int
    categoria: CategoriaTicket
    prioridad: PrioridadTicket = "media"
    resumen: str = Field(min_length=5, max_length=2000, description="Diagnóstico y pasos ya intentados con el cliente")
    origen: Literal["whatsapp", "web", "manual"] = "whatsapp"


class Ticket(_Modelo):
    id: int
    cliente_id: int
    categoria: CategoriaTicket
    prioridad: PrioridadTicket
    resumen: str
    estado: EstadoTicket
    tecnico: str | None = None
    creado: datetime
    cerrado: datetime | None = None


class Incidente(_Modelo):
    id: int
    zona: str
    descripcion: str
    inicio: datetime
    estimado_resolucion: datetime | None = None


# ---------- Ventas ----------

class ProspectoIn(BaseModel):
    nombre: str = Field(min_length=2, max_length=120)
    telefono: str = Field(description="Formato WhatsApp: 593982892471")
    cedula: str | None = Field(default=None, max_length=20)
    direccion: str | None = Field(default=None, max_length=200)
    referencia: str | None = Field(default=None, max_length=200)
    latitud: float | None = Field(default=None, ge=-90, le=90)
    longitud: float | None = Field(default=None, ge=-180, le=180)
    plan_id: int | None = None


class Prospecto(_Modelo):
    id: int
    nombre: str
    telefono: str
    cedula: str | None = None
    direccion: str | None = None
    referencia: str | None = None
    latitud: float | None = None
    longitud: float | None = None
    plan_id: int | None = None
    creado: datetime


class OrdenInstalacionIn(BaseModel):
    prospecto_id: int
    plan_id: int
    observaciones: str | None = Field(default=None, max_length=500)
    fecha_visita: datetime | None = Field(default=None, description="Si el agente ya acordó la visita con el cliente")


EstadoOrden = Literal["pendiente", "agendada", "instalada", "cancelada"]


class OrdenInstalacion(_Modelo):
    id: int
    prospecto_id: int
    plan_id: int
    estado: EstadoOrden
    observaciones: str | None = None
    fecha_visita: datetime | None = None
    creado: datetime


class HorarioInstalacion(_Modelo):
    """Una visita de instalación que el ERP puede agendar (disponibilidad de técnicos)."""

    zona: str
    inicio: datetime
    fin: datetime


# ---------- Usuarios del ERP (A1) ----------

class UsuarioERP(_Modelo):
    id: int
    nombre: str
    rol: str = Field(examples=["administrador", "cobrador", "operador"])
    permisos: list[str] = Field(description="Lo que puede ver/hacer; el asistente interno nunca excede estos permisos")


# ---------- Auditoría ----------

class AuditoriaIn(BaseModel):
    agente: str = Field(max_length=40, examples=["pagos", "soporte", "ventas", "asistente"])
    accion: str = Field(max_length=80, examples=["pago.registrado", "ticket.creado"])
    entidad: str | None = Field(default=None, max_length=40)
    entidad_id: int | None = None
    detalle: dict[str, Any] = Field(default_factory=dict)
    conversacion: str | None = Field(default=None, max_length=64, description="Id de la conversación (trazabilidad)")


class Auditoria(_Modelo):
    id: int
    creado: datetime


# ---------- Eventos ERP → plataforma (webhook) ----------

TipoEvento = Literal["pago.aprobado", "pago.rechazado", "ticket.cerrado", "servicio.reactivado", "incidente.resuelto"]


class EventoERP(BaseModel):
    """Lo que el ERP envía a POST {plataforma}/erp/eventos (firmado con HMAC-SHA256 en X-ERP-Signature).

    La plataforma lo usa para avisar al cliente por WhatsApp. El `id` permite deduplicar reenvíos.
    """

    id: str = Field(description="Único por evento; los reenvíos usan el mismo id")
    tipo: TipoEvento
    ocurrido: datetime
    cliente_id: int | None = None
    datos: dict[str, Any] = Field(default_factory=dict, examples=[{"pago_id": 77, "monto": 25.0}])


class ErrorERP(BaseModel):
    detail: str
