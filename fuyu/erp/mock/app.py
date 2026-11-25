"""ERP simulado: implementa de referencia el contrato de fuyu/erp/contrato.py.

Sirve para desarrollar y probar los agentes sin el ERP real, y como especificación ejecutable para su equipo.
  - En dev se monta en /erp-mock de la plataforma (clave de API: erp-mock-clave).
  - Suelto:  uvicorn fuyu.erp.mock.app:app --port 9000
"""

import secrets
from datetime import date
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, Security
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader

from fuyu.erp.contrato import (
    Auditoria,
    AuditoriaIn,
    ClienteResumen,
    Cobertura,
    DecisionPago,
    ErrorERP,
    EstadoCuenta,
    HorarioInstalacion,
    Incidente,
    OrdenInstalacion,
    OrdenInstalacionIn,
    Pago,
    PagoIn,
    Plan,
    Prospecto,
    ProspectoIn,
    Servicio,
    Ticket,
    TicketIn,
    UsuarioERP,
)
from fuyu.erp.mock.datos import BaseErp, Conflicto, Invalido, NoExiste

CLAVE_MOCK = "erp-mock-clave"
_cabecera = APIKeyHeader(name="X-API-Key", auto_error=False)

ERRORES = {401: {"model": ErrorERP}, 404: {"model": ErrorERP}, 409: {"model": ErrorERP}, 422: {"model": ErrorERP}}


def crear_app_mock(clave: str = CLAVE_MOCK, hoy=date.today) -> FastAPI:
    erp = BaseErp(hoy)

    def autenticar(api_key: str | None = Security(_cabecera)) -> None:
        if not api_key or not secrets.compare_digest(api_key.encode(), clave.encode()):
            raise HTTPException(401, "API key inválida o ausente")

    app = FastAPI(
        title="Contrato de integración ERP ↔ Agentes de IA",
        version="1.0",
        description=(
            "Lo que el ERP debe exponer para que los agentes de Fuyu operen. Autenticación: header `X-API-Key` "
            "(una clave por ISP; el ERP resuelve el ISP a partir de ella). Los POST aceptan `Idempotency-Key`: "
            "repetir la misma clave devuelve la respuesta original sin duplicar. Errores: JSON `{\"detail\": \"...\"}` "
            "con 401 (clave), 404 (no existe), 409 (conflicto/duplicado), 422 (datos inválidos)."
        ),
        dependencies=[Depends(autenticar)],
        responses=ERRORES,
    )
    app.state.erp = erp

    @app.exception_handler(NoExiste)
    async def _404(_: Request, e: NoExiste):
        return JSONResponse(status_code=404, content={"detail": str(e)})

    @app.exception_handler(Conflicto)
    async def _409(_: Request, e: Conflicto):
        return JSONResponse(status_code=409, content={"detail": str(e)})

    @app.exception_handler(Invalido)
    async def _422(_: Request, e: Invalido):
        return JSONResponse(status_code=422, content={"detail": str(e)})

    def idempotente(clave_idem: str | None, nombre: str, crear) -> Any:
        """Con Idempotency-Key repetida devuelve el mismo resultado sin volver a crear."""
        if not clave_idem:
            return crear()
        k = f"{nombre}:{clave_idem}"
        if k not in erp.idempotencia:
            erp.idempotencia[k] = crear()
        return erp.idempotencia[k]

    # ---- Clientes ----
    @app.get("/clientes", response_model=list[ClienteResumen], tags=["clientes"], summary="Identificar cliente")
    def buscar_clientes(
        telefono: str | None = Query(None, description="Formato WhatsApp 593982892471"),
        cedula: str | None = None,
        nombre: str | None = Query(None, description="Sin distinguir mayúsculas ni acentos; todas las palabras deben coincidir"),
    ):
        """Al menos un filtro. Máximo 10 resultados. Puede devolver varios (homónimos): el agente pide la cédula."""
        return erp.buscar_clientes(telefono, cedula, nombre)

    @app.get("/clientes/{cliente_id}", response_model=ClienteResumen, tags=["clientes"], summary="Datos de un cliente")
    def cliente(cliente_id: int):
        """Para avisarle por WhatsApp cuando llega un evento del ERP (que solo trae su `cliente_id`)."""
        return erp.cliente(cliente_id)

    @app.get("/clientes/{cliente_id}/estado-cuenta", response_model=EstadoCuenta, tags=["clientes"])
    def estado_cuenta(cliente_id: int):
        return erp.estado_cuenta(cliente_id)

    @app.get("/clientes/{cliente_id}/servicio", response_model=Servicio, tags=["clientes"])
    def servicio(cliente_id: int):
        return erp.servicio(cliente_id)

    # ---- Planes y cobertura ----
    @app.get("/planes", response_model=list[Plan], tags=["ventas"], summary="Planes vigentes")
    def planes():
        return erp.planes_vigentes()

    @app.get("/cobertura", response_model=Cobertura, tags=["ventas"], summary="Verificar cobertura")
    def cobertura(
        latitud: float | None = Query(None, ge=-90, le=90),
        longitud: float | None = Query(None, ge=-180, le=180),
        sector: str | None = Query(None, description="Alternativa cuando el cliente no comparte ubicación"),
    ):
        return erp.cobertura(latitud, longitud, sector)

    # ---- Pagos ----
    @app.get("/pagos", response_model=list[Pago], tags=["pagos"], summary="Buscar pagos (antifraude)")
    def buscar_pagos(banco: str | None = None, nro_transaccion: str | None = None, cliente_id: int | None = None):
        """Con `banco` + `nro_transaccion` el agente detecta comprobantes duplicados."""
        return erp.buscar_pagos(banco, nro_transaccion, cliente_id)

    @app.post("/pagos", response_model=Pago, status_code=201, tags=["pagos"], summary="Registrar pago reportado")
    def registrar_pago(datos: PagoIn, idempotency_key: str | None = Header(None)):
        """Siempre nace `pendiente_validacion`. 409 si ya existe (banco, nro_transaccion)."""
        return idempotente(idempotency_key, "pago", lambda: erp.registrar_pago(datos))

    @app.patch("/pagos/{pago_id}", response_model=Pago, tags=["pagos"], summary="Aprobar o rechazar un pago")
    def decidir_pago(pago_id: int, datos: DecisionPago):
        """Lo ejecuta personal de cobranza desde el ERP. Al aprobar se aplica a las facturas y, si queda al día,
        se reactiva el servicio. Genera los eventos `pago.aprobado`/`pago.rechazado` (y `servicio.reactivado`)."""
        return erp.decidir_pago(pago_id, datos)

    # ---- Tickets ----
    @app.post("/tickets", response_model=Ticket, status_code=201, tags=["soporte"])
    def crear_ticket(datos: TicketIn, idempotency_key: str | None = Header(None)):
        return idempotente(idempotency_key, "ticket", lambda: erp.crear_ticket(datos))

    @app.get("/tickets/{ticket_id}", response_model=Ticket, tags=["soporte"])
    def ver_ticket(ticket_id: int):
        return erp.ticket(ticket_id)

    @app.get("/incidentes", response_model=list[Incidente], tags=["soporte"], summary="Incidentes masivos activos")
    def incidentes(zona: str | None = None):
        """Para no crear tickets duplicados cuando hay una falla que afecta a toda una zona."""
        return erp.incidentes_en(zona)

    # ---- Ventas ----
    @app.post("/prospectos", response_model=Prospecto, status_code=201, tags=["ventas"])
    def crear_prospecto(datos: ProspectoIn, idempotency_key: str | None = Header(None)):
        return idempotente(idempotency_key, "prospecto", lambda: erp.crear_prospecto(datos))

    @app.get("/instalaciones/disponibilidad", response_model=list[HorarioInstalacion], tags=["ventas"],
             summary="Horarios de instalación disponibles")
    def disponibilidad(zona: str = Query(description="La zona que devolvió la verificación de cobertura"),
                       desde: date | None = Query(None, description="Primer día a considerar; por defecto, mañana")):
        """Ventanas de visita con técnico libre (máximo 8). El agente ofrece una y la envía en `fecha_visita` de la orden."""
        return erp.horarios_instalacion(zona, desde)

    @app.post("/ordenes-instalacion", response_model=OrdenInstalacion, status_code=201, tags=["ventas"])
    def crear_orden(datos: OrdenInstalacionIn, idempotency_key: str | None = Header(None)):
        return idempotente(idempotency_key, "orden", lambda: erp.crear_orden(datos))

    # ---- Usuarios y auditoría ----
    @app.get("/usuarios/me", response_model=UsuarioERP, tags=["asistente interno"], summary="Usuario y permisos")
    def usuario_actual(authorization: str | None = Header(None, description="Bearer <JWT del usuario del ERP>")):
        """El asistente interno actúa con los permisos de la persona que lo usa."""
        try:
            return erp.usuario(authorization)
        except NoExiste as e:
            raise HTTPException(401, str(e)) from e

    @app.post("/auditoria", response_model=Auditoria, status_code=201, tags=["auditoría"])
    def auditar(datos: AuditoriaIn, idempotency_key: str | None = Header(None)):
        """Toda acción de un agente deja un registro trazable en el ERP."""
        return idempotente(idempotency_key, "auditoria", lambda: erp.registrar_auditoria(datos))

    # ---- Solo del simulador (fuera del contrato) ----
    @app.get("/_mock/eventos", include_in_schema=False)
    def eventos():
        return erp.eventos

    @app.get("/_mock/auditoria", include_in_schema=False)
    def auditoria():
        return erp.auditoria

    @app.post("/_mock/reiniciar", include_in_schema=False)
    def reiniciar():
        erp.reiniciar()
        return Response(status_code=204)

    return app


app = crear_app_mock()
