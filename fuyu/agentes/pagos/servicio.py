"""Procesa la imagen que envía un cliente: descarga, hash, lectura, validaciones y guardado del comprobante."""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from fuyu.agentes.pagos import comprobante as cmp
from fuyu.agentes.pagos import imagen
from fuyu.agentes.pagos.modelos import Comprobante
from fuyu.canales.whatsapp.cliente import ClienteWhatsApp, ErrorWhatsApp
from fuyu.canales.whatsapp.mensajes import MensajeEntrante
from fuyu.erp.cliente import ClienteErp, ErpError
from fuyu.nucleo.config import Settings
from fuyu.nucleo.modelos import Contacto, Tenant
from fuyu.orquestador.llm import ModeloLLM

log = logging.getLogger(__name__)

# Un comprobante leído espera la confirmación del cliente hasta este plazo.
VIGENCIA_CONFIRMACION = timedelta(hours=24)

NO_LEGIBLE = ("No pude leer bien la imagen, mi estimado/a. ¿Podría enviarme otra foto del comprobante, "
              "completa y con buena luz? 🙏")
NO_ES_COMPROBANTE = ("Recibí su imagen, pero no parece un comprobante de pago. Si es un pago, envíeme la captura o "
                     "foto del comprobante; si no, cuénteme en qué le puedo ayudar. 😊")
NO_SE_PUDO_DESCARGAR = "No pude abrir la imagen que me envió. ¿Podría enviarla de nuevo, por favor? 🙏"
SIN_CLIENTE = "No encuentro su número registrado como cliente"

Tipo = Literal["respuesta", "traspaso", "agente"]


@dataclass
class ResultadoImagen:
    tipo: Tipo  # respuesta: texto fijo | traspaso: pasa a una persona | agente: sigue el agente de pagos
    texto: str | None = None
    motivo: str | None = None


def procesar_imagen(
    db: Session, tenant: Tenant, contacto: Contacto, mensaje: MensajeEntrante, *, whatsapp: ClienteWhatsApp,
    erp: ClienteErp, llm: ModeloLLM, settings: Settings,
) -> ResultadoImagen:
    if not mensaje.media_id:
        return ResultadoImagen("respuesta", NO_SE_PUDO_DESCARGAR)
    try:
        contenido, _ = whatsapp.descargar_media(mensaje.media_id)
        mime = imagen.validar(contenido)
        hash_img = imagen.hash_perceptual(contenido)
    except (ErrorWhatsApp, imagen.ImagenInvalida) as e:
        log.warning("No se pudo obtener la imagen %s: %s", mensaje.media_id, e)
        return ResultadoImagen("respuesta", NO_SE_PUDO_DESCARGAR)

    # La misma imagen del mismo cliente: no se vuelve a leer (ahorra una llamada al modelo).
    if any(c.contacto_id == contacto.id and c.estado != "descartado" for c in cmp.imagen_ya_vista(db, tenant.id, hash_img)):
        return ResultadoImagen("respuesta", "Ya recibí ese comprobante antes, mi estimado/a. Una persona de cobranza lo "
                                            "está revisando; le avisaremos por aquí. 🙏")

    ext = cmp.extraer(llm, contenido, mime)
    if not ext.es_comprobante:
        return ResultadoImagen("respuesta", NO_ES_COMPROBANTE)
    if not ext.legible:
        return ResultadoImagen("respuesta", NO_LEGIBLE)

    try:
        clientes = erp.buscar_clientes(telefono=contacto.telefono)
        if len(clientes) != 1:
            return ResultadoImagen("traspaso", motivo=f"{SIN_CLIENTE} o hay varios con él; envió un comprobante")
        cliente_id = clientes[0].id
        hoy = mensaje.recibido.astimezone(tenant.zona).date()  # el día del ISP, no el de UTC
        v = cmp.validar(db, tenant, contacto, erp, cliente_id=cliente_id, ext=ext, hash_img=hash_img, hoy=hoy,
                        antiguedad_max_dias=settings.comprobante_antiguedad_max_dias)
    except ErpError as e:
        log.error("El ERP falló al validar un comprobante: %s", e)
        return ResultadoImagen("traspaso", motivo="El ERP no respondió al validar un comprobante")

    extraido = ext.model_dump(mode="json")
    validaciones = {"hallazgos": v.hallazgos, "nivel": v.nivel, "monto_vs_deuda": v.monto_vs_deuda,
                    "deuda_total": float(v.deuda_total) if v.deuda_total is not None else None}
    fila = Comprobante(
        tenant_id=tenant.id, contacto_id=contacto.id, hash_imagen=hash_img, imagen=contenido, mime=mime,
        extraido=extraido, validaciones=validaciones, riesgo=v.riesgo, estado="pendiente_confirmacion",
        expira=mensaje.recibido + timedelta(days=settings.comprobante_retencion_dias))

    if v.bloqueo:
        tipo, detalle = v.bloqueo
        fila.estado = "repetido" if tipo == "repetido" else "bloqueado"
        db.add(fila)
        db.commit()
        if tipo == "repetido":
            return ResultadoImagen("respuesta", f"{detalle}. Una persona de cobranza lo revisa; le avisaremos por aquí. 🙏")
        return ResultadoImagen("traspaso", motivo=f"Comprobante sospechoso: {detalle}")

    if ext.faltantes:
        fila.estado = "incompleto"
    else:
        fila.pago = {
            "monto": str(ext.monto), "fecha_pago": ext.fecha.isoformat(), "banco": ext.banco,
            "nro_transaccion": ext.nro_transaccion, "cuenta_destino": ext.cuenta_destino, "titular": ext.titular,
            "hash_imagen": hash_img, "riesgo": v.riesgo, "origen": "whatsapp",
            "validaciones": {**validaciones, "extraido": extraido},
        }
    db.add(fila)
    db.commit()
    return ResultadoImagen("agente")


def pendiente(db: Session, tenant_id: int, contacto_id: int, ahora: datetime) -> Comprobante | None:
    """El último comprobante del cliente que espera su confirmación (o que quedó incompleto), si sigue vigente."""
    return db.scalar(
        select(Comprobante).where(
            Comprobante.tenant_id == tenant_id, Comprobante.contacto_id == contacto_id,
            Comprobante.estado.in_(("pendiente_confirmacion", "incompleto")),
            Comprobante.creado >= ahora - VIGENCIA_CONFIRMACION)
        .order_by(Comprobante.id.desc()).limit(1))


def marcar_registrado(db: Session, c: Comprobante, pago_id: int) -> None:
    c.estado, c.pago_id = "registrado", pago_id
    db.commit()


def nota_para_el_agente(c: Comprobante) -> str:
    """Contexto de sistema para el agente de pagos: lo que se leyó, sin revelar el puntaje de riesgo."""
    e = c.extraido
    leido = (f"banco {e.get('banco')}, n.º de transacción {e.get('nro_transaccion')}, monto {e.get('monto')}, "
             f"fecha {e.get('fecha')}, cuenta destino {e.get('cuenta_destino')}")
    if c.estado == "incompleto":
        faltan = ", ".join(cmp.Extraccion.model_validate(e).faltantes)
        return (f"El cliente envió una imagen de comprobante, pero no se pudo leer: {faltan}. Datos leídos: {leido}. "
                "Pídale esos datos por escrito; cuando los tenga, use verificar_pago_duplicado y registrar_pago.")
    vs = c.validaciones.get("monto_vs_deuda")
    deuda = c.validaciones.get("deuda_total")
    contexto = {"total": "cubre toda su deuda", "parcial": f"es un abono (su deuda es ${deuda})",
                "excedente": f"es mayor que su deuda (${deuda})", "sin_deuda": "no tiene deuda pendiente"}.get(vs, "")
    return (f"El cliente envió una imagen de comprobante y ya fue leída: {leido}. El monto {contexto}. "
            "Repítale esos datos y pídale que confirme que son correctos. Si confirma, llame registrar_comprobante "
            "con cliente_confirmo=true. Si corrige algún dato, no registre: use pasar_a_humano. Aclare que el pago "
            "queda pendiente hasta que una persona de cobranza lo valide. No mencione riesgos ni validaciones internas.")


def purgar_imagenes_vencidas(db: Session, ahora: datetime) -> int:
    """Retención limitada (Ley de Protección de Datos): borra la imagen y conserva hash, datos y validaciones."""
    r = db.execute(update(Comprobante).where(Comprobante.expira < ahora, Comprobante.imagen.is_not(None))
                   .values(imagen=None))
    db.commit()
    return r.rowcount
