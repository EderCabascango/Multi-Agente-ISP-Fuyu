"""Procesa la imagen que envía un cliente: descarga, hash, lectura, validaciones y guardado del comprobante."""

import logging
import re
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
from fuyu.canales.whatsapp.modelos import Mensaje
from fuyu.erp.cliente import ClienteErp, ErpError
from fuyu.identidad import servicio as identidad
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

# Quien manda la foto y enseguida escribe «pago del mes» está poniendo un pie de foto: no necesita una segunda respuesta.
VENTANA_PIE = timedelta(seconds=20)
_DICE_PAGO = re.compile(r"\b(pago|pagu[eé]|pagado|mensualidad|comprobante|dep[oó]sito|transferencia|adjunto|enero|febrero|marzo|abril|"
                        r"mayo|junio|julio|agosto|sep?tiembre|octubre|noviembre|diciembre)\b", re.IGNORECASE)
# Si además pregunta, confirma, niega, reporta una falla o trae números (cédula), SÍ hay que responder.
_PIDE_ALGO = re.compile(r"\?|\d{5,}|\b(s[ií]|no|sin|correcto|mal|error|falla|lento|cu[aá]nto|ayuda|persona|asesor)\b", re.IGNORECASE)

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
    previas = [c for c in cmp.imagen_ya_vista(db, tenant.id, hash_img) if c.contacto_id == contacto.id and c.estado != "descartado"]
    if previas:
        if previas[0].estado == "esperando_verificacion":
            return ResultadoImagen("agente")  # ya llegó, pero falta saber a nombre de qué cliente es
        return ResultadoImagen("respuesta", "Ya recibí ese comprobante antes, mi estimado/a. Una persona de cobranza lo "
                                            "está revisando; le avisaremos por aquí. 🙏")

    ext = cmp.extraer(llm, contenido, mime)
    if not ext.es_comprobante:
        return ResultadoImagen("respuesta", NO_ES_COMPROBANTE)
    if not ext.legible:
        return ResultadoImagen("respuesta", NO_LEGIBLE)

    # El comprobante se guarda ya leído, pero NO se valida contra ningún cliente: el número que escribe puede ser un familiar
    # o un tercero. Se valida cuando se sabe a nombre de quién es (verificación básica con la cédula del titular).
    fila = Comprobante(
        tenant_id=tenant.id, contacto_id=contacto.id, hash_imagen=hash_img, imagen=contenido, mime=mime,
        extraido=ext.model_dump(mode="json"), validaciones={}, riesgo=0, estado="esperando_verificacion",
        expira=mensaje.recibido + timedelta(days=settings.comprobante_retencion_dias))
    db.add(fila)
    db.commit()
    v, _ = identidad.vigente(db, tenant.id, contacto.id, mensaje.recibido, settings)
    if v is None:
        return ResultadoImagen("agente")  # el agente pregunta a nombre de qué cliente es y pide la cédula
    return completar_validacion(db, tenant, contacto, fila, v.cliente_id, erp, settings, mensaje.recibido)


def completar_validacion(
    db: Session, tenant: Tenant, contacto: Contacto, c: Comprobante, cliente_id: int, erp: ClienteErp, settings: Settings,
    ahora: datetime,
) -> ResultadoImagen:
    """Valida un comprobante ya leído contra el cliente verificado: duplicados, cuenta, fecha y monto (todo en código)."""
    ext = cmp.Extraccion.model_validate(c.extraido)
    try:
        hoy = ahora.astimezone(tenant.zona).date()  # el día del ISP, no el de UTC
        v = cmp.validar(db, tenant, contacto, erp, cliente_id=cliente_id, ext=ext, hash_img=c.hash_imagen, hoy=hoy,
                        antiguedad_max_dias=settings.comprobante_antiguedad_max_dias, excluir_id=c.id)
    except ErpError as e:
        log.error("El ERP falló al validar un comprobante: %s", e)
        return ResultadoImagen("traspaso", motivo="El ERP no respondió al validar un comprobante")

    validaciones = {"hallazgos": v.hallazgos, "nivel": v.nivel, "monto_vs_deuda": v.monto_vs_deuda,
                    "deuda_total": float(v.deuda_total) if v.deuda_total is not None else None}
    c.validaciones, c.riesgo = validaciones, v.riesgo

    if v.bloqueo:
        tipo, detalle = v.bloqueo
        c.estado = "repetido" if tipo == "repetido" else "bloqueado"
        db.commit()
        if tipo == "repetido":
            return ResultadoImagen("respuesta", f"{detalle}. Una persona de cobranza lo revisa; le avisaremos por aquí. 🙏")
        return ResultadoImagen("traspaso", motivo=f"Comprobante sospechoso: {detalle}")

    if ext.faltantes:
        c.estado = "incompleto"
    else:
        c.estado = "pendiente_confirmacion"
        c.pago = {
            "monto": str(ext.monto), "fecha_pago": ext.fecha.isoformat(), "banco": ext.banco,
            "nro_transaccion": ext.nro_transaccion, "cuenta_destino": ext.cuenta_destino, "titular": ext.titular,
            "hash_imagen": c.hash_imagen, "riesgo": v.riesgo, "origen": "whatsapp",
            "validaciones": {**validaciones, "extraido": c.extraido},
        }
    db.commit()
    return ResultadoImagen("agente")


def pendiente(db: Session, tenant_id: int, contacto_id: int, ahora: datetime) -> Comprobante | None:
    """El último comprobante del cliente que espera su confirmación (o que quedó incompleto), si sigue vigente."""
    return db.scalar(
        select(Comprobante).where(
            Comprobante.tenant_id == tenant_id, Comprobante.contacto_id == contacto_id,
            Comprobante.estado.in_(("pendiente_confirmacion", "incompleto", "esperando_verificacion")),
            Comprobante.creado >= ahora - VIGENCIA_CONFIRMACION)
        .order_by(Comprobante.id.desc()).limit(1))


def es_pie_del_comprobante(db: Session, tenant_id: int, contacto_id: int, mensaje: MensajeEntrante) -> bool:
    """¿Es un texto corto sobre el pago, escrito segundos después de la foto (antes de que pudiera leer nuestra respuesta)?"""
    texto = (mensaje.texto or "").strip()
    if mensaje.tipo != "text" or len(texto) > 60 or not _DICE_PAGO.search(texto) or _PIDE_ALGO.search(texto):
        return False
    if pendiente(db, tenant_id, contacto_id, mensaje.recibido) is None:
        return False
    foto = db.scalar(select(Mensaje).where(Mensaje.tenant_id == tenant_id, Mensaje.contacto_id == contacto_id,
                                           Mensaje.direccion == "entrante", Mensaje.tipo == "image")
                     .order_by(Mensaje.id.desc()).limit(1))
    try:
        enviada = datetime.fromtimestamp(int(foto.datos["timestamp"]), mensaje.recibido.tzinfo)
    except (AttributeError, KeyError, TypeError, ValueError):
        return False
    return timedelta(0) <= mensaje.recibido - enviada <= VENTANA_PIE


def marcar_registrado(db: Session, c: Comprobante, pago_id: int) -> None:
    c.estado, c.pago_id = "registrado", pago_id
    db.commit()


def nota_para_el_agente(c: Comprobante, nivel: str = identidad.NINGUNO) -> str:
    """Contexto de sistema para el agente de pagos: lo que se leyó, sin riesgos ni, salvo verificación fuerte, montos de deuda."""
    e = c.extraido
    leido = (f"banco {e.get('banco')}, n.º de transacción {e.get('nro_transaccion')}, monto {e.get('monto')}, "
             f"fecha {e.get('fecha')}, cuenta destino {(e.get('cuenta_destino') or '').replace('*', '•') or None}")
    if c.estado == "esperando_verificacion":
        return (f"El cliente envió la imagen de un comprobante y ya fue leída: {leido}. Todavía no se sabe a nombre de qué "
                "cliente es el pago: pida SOLO la cédula del titular, en una frase corta, y use verificar_cedula. No diga nada del "
                "cliente ni de su cuenta hasta verificarlo. Al verificar, la plataforma revisará el comprobante y le dirá cómo seguir.")
    if c.estado == "incompleto":
        faltan = ", ".join(cmp.Extraccion.model_validate(e).faltantes)
        return (f"El cliente envió una imagen de comprobante, pero no se pudo leer: {faltan}. Datos leídos: {leido}. "
                "Pídale esos datos por escrito; cuando los tenga, use verificar_pago_duplicado y registrar_pago.")
    contexto = ""
    if nivel == identidad.FUERTE:  # solo con código de un solo uso se puede hablar de la deuda
        vs = c.validaciones.get("monto_vs_deuda")
        deuda = c.validaciones.get("deuda_total")
        contexto = {"total": "cubre toda su deuda", "parcial": f"es un abono (su deuda es ${deuda})",
                    "excedente": f"es mayor que su deuda (${deuda})", "sin_deuda": "no tiene deuda pendiente"}.get(vs, "")
        contexto = f" El monto {contexto}." if contexto else ""
    return (f"El cliente envió una imagen de comprobante y ya fue leída: {leido}.{contexto} "
            "Repítale esos datos y pídale que confirme que son correctos. Si confirma, llame registrar_comprobante "
            "con cliente_confirmo=true. Si corrige algún dato, no registre: use pasar_a_humano. Aclare que el pago "
            "queda pendiente hasta que una persona de cobranza lo valide. No mencione riesgos, validaciones internas, "
            "saldos ni si el monto cubre su deuda.")


def purgar_imagenes_vencidas(db: Session, ahora: datetime) -> int:
    """Retención limitada (Ley de Protección de Datos): borra la imagen y conserva hash, datos y validaciones."""
    r = db.execute(update(Comprobante).where(Comprobante.expira < ahora, Comprobante.imagen.is_not(None))
                   .values(imagen=None))
    db.commit()
    return r.rowcount
