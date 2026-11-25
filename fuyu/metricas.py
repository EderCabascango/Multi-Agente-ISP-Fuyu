"""Métricas de operación de un ISP: lo que el documento técnico pide medir (§3.4, §5.3) y el control de costos."""

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from fuyu.agentes.asistente.modelos import AsistenteTurno
from fuyu.agentes.pagos.modelos import Comprobante
from fuyu.canales.whatsapp.modelos import Mensaje
from fuyu.erp.modelos import EventoRecibido
from fuyu.gateway.modelos import LlamadaHerramienta
from fuyu.nucleo.db import get_db
from fuyu.nucleo.modelos import Contacto, Tenant
from fuyu.nucleo.seguridad import tenant_actual
from fuyu.nucleo.tiempo import obtener_ahora
from fuyu.orquestador import uso

router = APIRouter(prefix="/metricas", tags=["métricas"])


def _tasa(a: int, b: int) -> float | None:
    return round(a / b, 4) if b else None


@router.get("")
def metricas(
    dias: int = Query(30, ge=1, le=365),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(tenant_actual),
    ahora: datetime = Depends(obtener_ahora),
):
    desde, t = ahora - timedelta(days=dias), tenant.id

    # Conversaciones y escalamiento
    activas = db.scalar(select(func.count(func.distinct(Mensaje.contacto_id))).where(
        Mensaje.tenant_id == t, Mensaje.direccion == "entrante", Mensaje.creado >= desde)) or 0
    traspasos = db.scalar(select(func.count()).select_from(Contacto).where(Contacto.tenant_id == t,
                                                                          Contacto.traspaso_en >= desde)) or 0
    msgs = dict(db.execute(select(Mensaje.direccion, func.count()).where(Mensaje.tenant_id == t, Mensaje.creado >= desde)
                           .group_by(Mensaje.direccion)).all())

    # Herramientas
    filas = db.execute(select(LlamadaHerramienta.herramienta, LlamadaHerramienta.resultado, func.count())
                       .where(LlamadaHerramienta.tenant_id == t, LlamadaHerramienta.creado >= desde)
                       .group_by(LlamadaHerramienta.herramienta, LlamadaHerramienta.resultado)).all()
    por_herramienta: dict[str, dict[str, int]] = {}
    for nombre, resultado, n in filas:
        por_herramienta.setdefault(nombre, {})[resultado] = n
    total = sum(n for *_, n in filas)
    ok = lambda h: por_herramienta.get(h, {}).get("ok", 0)  # noqa: E731

    # Pagos
    nivel = case((Comprobante.riesgo < 30, "bajo"), (Comprobante.riesgo < 60, "medio"), else_="alto").label("nivel")
    riesgo = dict(db.execute(select(nivel, func.count()).where(Comprobante.tenant_id == t, Comprobante.creado >= desde,
                                                              Comprobante.estado != "bloqueado").group_by(nivel)).all())
    bloqueados = db.scalar(select(func.count()).select_from(Comprobante).where(
        Comprobante.tenant_id == t, Comprobante.creado >= desde, Comprobante.estado == "bloqueado")) or 0

    # Asistente interno
    consultas = dict(db.execute(select(AsistenteTurno.rol, func.count()).where(
        AsistenteTurno.tenant_id == t, AsistenteTurno.creado >= desde).group_by(AsistenteTurno.rol)).all())
    val = dict(db.execute(select(AsistenteTurno.valoracion, func.count()).where(
        AsistenteTurno.tenant_id == t, AsistenteTurno.creado >= desde, AsistenteTurno.valoracion.is_not(None))
        .group_by(AsistenteTurno.valoracion)).all())

    # Consumo del LLM del mes
    u = uso.consumo(db, t, ahora)
    tokens = (u.tokens_entrada + u.tokens_salida) if u else 0

    eventos = dict(db.execute(select(EventoRecibido.resultado, func.count()).where(
        EventoRecibido.tenant_id == t, EventoRecibido.recibido >= desde).group_by(EventoRecibido.resultado)).all())
    return {
        "periodo": {"dias": dias, "desde": desde},
        "conversaciones": {
            "nuevas": db.scalar(select(func.count()).select_from(Contacto).where(Contacto.tenant_id == t, Contacto.creado >= desde)),
            "activas": activas, "traspasos": traspasos, "tasa_escalamiento": _tasa(traspasos, activas),
            "esperando_a_una_persona": db.scalar(select(func.count()).select_from(Contacto).where(
                Contacto.tenant_id == t, Contacto.modo == "humano")),
        },
        "mensajes": {"entrantes": msgs.get("entrante", 0), "salientes": msgs.get("saliente", 0)},
        "herramientas": {
            "llamadas": total,
            "tasa_error": _tasa(sum(v.get("error", 0) for v in por_herramienta.values()), total),
            "denegadas": sum(v.get("denegado", 0) for v in por_herramienta.values()),
            "por_herramienta": por_herramienta,
        },
        "pagos": {"comprobantes_por_riesgo": {k: riesgo.get(k, 0) for k in ("bajo", "medio", "alto")},
                  "comprobantes_bloqueados": bloqueados,
                  "registrados_por_el_bot": ok("registrar_comprobante") + ok("registrar_pago")},
        "ventas": {"prospectos": ok("crear_prospecto"), "ordenes": ok("crear_orden_instalacion"),
                   "conversion": _tasa(ok("crear_orden_instalacion"), ok("crear_prospecto"))},
        "asistente": {"consultas": sum(consultas.values()), "por_rol": consultas,
                      "valoracion": {"util": val.get(1, 0), "no_util": val.get(-1, 0)}},
        "uso_llm": {"periodo": uso.periodo(ahora), "tokens": tokens, "llamadas": u.llamadas if u else 0,
                    "mensajes": u.mensajes if u else 0, "limite_tokens_mes": tenant.limite_tokens_mes,
                    "porcentaje_del_limite": _tasa(tokens, tenant.limite_tokens_mes) if tenant.limite_tokens_mes else None},
        "eventos_erp": eventos,
    }
