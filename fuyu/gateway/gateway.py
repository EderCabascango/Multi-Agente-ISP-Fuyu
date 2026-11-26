"""Ejecución de herramientas: permisos, validación, errores seguros y auditoría."""

import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from fuyu.erp.cliente import (
    ErpConflicto,
    ErpDatosInvalidos,
    ErpError,
    ErpNoAutorizado,
    ErpNoConfigurado,
    ErpNoDisponible,
    ErpNoEncontrado,
    FabricaErp,
    erp_de_tenant,
)
from fuyu.canales.whatsapp.cliente import ClienteWhatsApp
from fuyu.erp.contrato import AuditoriaIn, UsuarioERP
from fuyu.gateway.catalogo import CATALOGO
from fuyu.gateway.herramienta import ErrorHerramienta, Herramienta, Resultado
from fuyu.gateway.externos import envolver_campos
from fuyu.gateway.modelos import LlamadaHerramienta
from fuyu.identidad import servicio as identidad
from fuyu.identidad.modelos import Verificacion
from fuyu.gateway.redaccion import redactar, redactar_texto
from fuyu.nucleo.modelos import Contacto, Tenant

log = logging.getLogger(__name__)
_MAX_DETALLE = 500
_FALTA_NIVEL = {
    identidad.NUMERO: ("No se pudo identificar al cliente. Pídale solo la cédula del titular y use "
                       "verificar_cedula. No dé ningún dato del cliente ni diga si existe."),
    identidad.BASICA: ("Para esto se necesita verificar la cédula del titular con verificar_cedula (el número de WhatsApp solo no "
                       "basta). No dé ningún dato del cliente ni diga si existe."),
    identidad.FUERTE: ("Para dar saldos, deudas o montos hacen falta DOS pasos: la cédula del titular (verificar_cedula) y un código "
                       "enviado a su WhatsApp registrado (solicitar_codigo, luego confirmar_codigo). Explíqueselo con amabilidad y "
                       "mientras tanto no mencione montos, meses ni facturas: solo que su pago queda en revisión."),
}


@dataclass
class Contexto:
    """Con quién y en nombre de quién actúa el agente. Lo fija la plataforma, nunca el modelo."""

    tenant: Tenant
    agente: str
    conversacion: str
    contacto: Contacto | None = None
    cliente_id: int | None = None  # solo tras verificar al menos con la cédula (verificar_cedula): el número NO basta
    nivel: str = identidad.NINGUNO  # nivel de verificación de quien escribe: ninguno | basica | fuerte
    verificacion: Verificacion | None = None  # a quién se verificó, qué dijo ser y desde qué número
    ahora: datetime | None = None  # el reloj de la conversación (la hora del mensaje); None = el real
    whatsapp: ClienteWhatsApp | None = None  # para enviar el código de un solo uso
    al_verificar: Callable[[], str | None] | None = None  # se llama al verificar la cédula (p. ej. completar un comprobante)
    prospecto_id: int | None = None  # se llena con crear_prospecto
    clave_idempotencia: str | None = None  # la fija el gateway en cada llamada
    # Comprobante leído y validado por la plataforma (PagoIn sin cliente_id), a la espera de que el cliente confirme.
    pago_pendiente: dict[str, Any] | None = None
    al_registrar: Callable[[int], None] | None = None  # recibe el id del pago creado en el ERP
    usuario: UsuarioERP | None = None  # solo el asistente interno: la persona del ERP que está preguntando
    db: Session | None = None  # lo fija el gateway
    embeber: Callable[[list[str]], list[list[float]]] | None = None  # embeddings, para la base de conocimiento
    fuentes: list[dict[str, Any]] = field(default_factory=list)  # de dónde salió lo que se respondió (citas)

    def reloj(self) -> datetime:
        return self.ahora or datetime.now(timezone.utc)


class ToolGateway:
    def __init__(self, db: Session, contexto: Contexto, fabrica_erp: FabricaErp = erp_de_tenant):
        self._db = db
        self.contexto = contexto
        contexto.db = db
        self._fabrica_erp = fabrica_erp

    # ---- Lo que ve el modelo ----

    def herramientas(self) -> list[Herramienta]:
        """Solo las del agente, y solo si el ISP contrató ese agente."""
        if not self._agente_habilitado():
            return []
        return [h for h in CATALOGO.values() if self.contexto.agente in h.agentes and self._permitida(h)]

    def esquemas(self) -> list[dict[str, Any]]:
        return [h.esquema() for h in self.herramientas()]

    # ---- Ejecución ----

    def ejecutar(self, nombre: str, argumentos: dict[str, Any] | None = None) -> Resultado:
        inicio = time.monotonic()
        argumentos = argumentos or {}
        resultado, estado = self._ejecutar(nombre, argumentos)
        self._auditar(nombre, argumentos, resultado, estado, int((time.monotonic() - inicio) * 1000))
        return resultado

    def _permitida(self, h: Herramienta) -> bool:
        """El asistente interno nunca excede los permisos de quien pregunta: sin el permiso, ni siquiera ve la herramienta."""
        if self.contexto.agente != "asistente":
            return True
        u = self.contexto.usuario
        return u is not None and (h.permiso is None or h.permiso in u.permisos)

    def _agente_habilitado(self) -> bool:
        t = self.contexto.tenant
        return t.activo and self.contexto.agente in (t.agentes or [])

    def _ejecutar(self, nombre: str, argumentos: dict[str, Any]) -> tuple[Resultado, str]:
        ctx = self.contexto
        herramienta = CATALOGO.get(nombre)
        if herramienta is None:
            return _falla("herramienta_desconocida", f"No existe la herramienta «{nombre}»"), "denegado"
        if not self._agente_habilitado() or ctx.agente not in herramienta.agentes:
            return _falla("no_permitido", "Esta herramienta no está disponible para este agente"), "denegado"
        if not self._permitida(herramienta):
            return _falla("sin_permiso", "Su rol no tiene permiso para consultar esto"), "denegado"
        try:
            entrada = herramienta.entrada.model_validate(argumentos)
        except ValidationError as e:
            return _falla("argumentos_invalidos", _resumen_validacion(e)), "error"
        if not identidad.alcanza(ctx.nivel, herramienta.nivel_minimo):
            return _falla("verificacion_requerida", _FALTA_NIVEL[herramienta.nivel_minimo]), "denegado"
        if herramienta.requiere_cliente and ctx.cliente_id is None:
            return _falla("cliente_no_identificado", _FALTA_NIVEL[identidad.NUMERO]), "error"
        try:
            erp = self._fabrica_erp(ctx.tenant) if herramienta.usa_erp else None
        except ErpNoConfigurado:
            return _falla("erp_no_configurado", "El ERP de este ISP no está configurado"), "error"

        ctx.clave_idempotencia = self._clave_idempotencia(nombre, argumentos)
        try:
            datos = herramienta.ejecutar(erp, entrada, ctx)
        except ErrorHerramienta as e:
            return _falla(e.codigo, e.mensaje), "error"
        except ErpNoEncontrado:
            return _falla("no_encontrado", "El ERP no encontró lo solicitado"), "error"
        except (ErpConflicto, ErpDatosInvalidos) as e:
            return _falla("rechazado_por_erp", e.detalle), "error"
        except ErpNoAutorizado:
            log.error("El ERP del tenant %s rechazó la clave de API", ctx.tenant.slug)
            return _falla("erp_no_disponible", "No se pudo consultar el ERP en este momento"), "error"
        except (ErpNoDisponible, ErpError):
            return _falla("erp_no_disponible", "No se pudo consultar el ERP en este momento"), "error"
        except Exception:
            log.exception("La herramienta %s falló (tenant %s)", nombre, ctx.tenant.slug)
            self._db.rollback()
            return _falla("error_interno", "La herramienta falló; no se pudo completar"), "error"

        if ctx.agente == "asistente" and herramienta.externos:
            datos = envolver_campos(datos, herramienta.externos)  # el texto de clientes y documentos entra como dato, no como orden
        if herramienta.escribe and erp is not None:
            self._auditar_en_erp(erp, herramienta, datos)
        return Resultado(ok=True, datos=datos), "ok"

    def _clave_idempotencia(self, nombre: str, argumentos: dict[str, Any]) -> str:
        """Misma conversación + misma herramienta + mismos argumentos = misma operación, aunque se repita."""
        ctx = self.contexto
        crudo = json.dumps([ctx.tenant.id, ctx.conversacion, nombre, argumentos], sort_keys=True, default=str)
        return hashlib.sha256(crudo.encode()).hexdigest()

    def _auditar_en_erp(self, erp, herramienta: Herramienta, datos: Any) -> None:
        """Mejor esfuerzo: la acción ya ocurrió; un fallo de la bitácora del ERP no debe deshacerla."""
        ctx = self.contexto
        try:
            erp.auditar(
                AuditoriaIn(
                    agente=ctx.agente,
                    accion=f"herramienta.{herramienta.nombre}",
                    entidad_id=datos.get("id") if isinstance(datos, dict) else None,
                    conversacion=ctx.conversacion[:64],
                ),
                clave_idempotencia=self._clave_idempotencia("auditoria:" + herramienta.nombre, {"d": str(datos)}),
            )
        except Exception:
            log.warning("No se pudo registrar %s en la auditoría del ERP", herramienta.nombre, exc_info=True)

    def _auditar(self, nombre: str, argumentos: dict, r: Resultado, estado: str, ms: int) -> None:
        ctx = self.contexto
        try:
            self._db.add(
                LlamadaHerramienta(
                    tenant_id=ctx.tenant.id,
                    contacto_id=ctx.contacto.id if ctx.contacto else None,
                    agente=ctx.agente,
                    cliente_id=ctx.cliente_id,
                    nivel=ctx.nivel,
                    herramienta=nombre[:60],
                    conversacion=ctx.conversacion[:64],
                    # Nunca se guarda en claro lo que el cliente o el modelo escribió: puede traer cédula, cuentas o tarjetas.
                    argumentos=({"codigo": "***"} if nombre == "confirmar_codigo"
                                else redactar(json.loads(json.dumps(argumentos, default=str)))),
                    resultado=estado,
                    codigo=r.codigo,
                    detalle=redactar_texto(r.mensaje or "")[:_MAX_DETALLE] or None,
                    duracion_ms=ms,
                )
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
            log.exception("No se pudo guardar la auditoría de %s", nombre)


def _falla(codigo: str, mensaje: str) -> Resultado:
    return Resultado(ok=False, codigo=codigo, mensaje=mensaje)


def _resumen_validacion(e: ValidationError) -> str:
    partes = [f"{'.'.join(str(x) for x in err['loc']) or 'argumentos'}: {err['msg']}" for err in e.errors()[:5]]
    return "; ".join(partes)
