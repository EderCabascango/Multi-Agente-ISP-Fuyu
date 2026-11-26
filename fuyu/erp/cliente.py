"""Cliente HTTP del ERP: la única puerta de los agentes hacia los datos del ISP.

Cumple el contrato de fuyu/erp/contrato.py. Los POST llevan `Idempotency-Key`, así que un reintento
tras un corte de red nunca duplica un pago, un ticket o una orden.
"""

import logging
import time
import uuid
from collections.abc import Callable
from datetime import date
from functools import lru_cache
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, TypeAdapter

from fuyu.erp.contrato import (
    Auditoria,
    AuditoriaIn,
    ClienteResumen,
    Cobertura,
    DecisionPago,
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
from fuyu.nucleo.modelos import Tenant
from fuyu.nucleo.secretos import descifrar

log = logging.getLogger(__name__)
T = TypeVar("T")
_REINTENTABLES = {429, 500, 502, 503, 504}


class ErpError(Exception):
    def __init__(self, status: int, detalle: str):
        super().__init__(f"ERP respondió {status}: {detalle}")
        self.status = status
        self.detalle = detalle


class ErpNoAutorizado(ErpError): ...
class ErpNoEncontrado(ErpError): ...
class ErpConflicto(ErpError): ...
class ErpDatosInvalidos(ErpError): ...
class ErpNoDisponible(ErpError):
    """Red caída o el ERP falla (5xx) aun después de reintentar."""


class ErpNoConfigurado(RuntimeError):
    """El tenant no tiene url y clave del ERP."""


# 400 y 422 son «datos inválidos»: el contrato usa 422, el ERP real (Django REST) usa 400.
_POR_STATUS = {
    400: ErpDatosInvalidos,
    401: ErpNoAutorizado,
    403: ErpNoAutorizado,
    404: ErpNoEncontrado,
    409: ErpConflicto,
    422: ErpDatosInvalidos,
}


class ClienteErp:
    def __init__(
        self,
        url: str,
        clave: str,
        http: httpx.Client | None = None,
        reintentos: int = 2,
        espera_base: float = 0.4,
    ):
        self._url = url.rstrip("/")
        self._clave = clave
        self._http = http or httpx.Client(timeout=15)
        self.reintentos = reintentos
        self.espera_base = espera_base

    def _pedir(
        self,
        metodo: str,
        ruta: str,
        *,
        params: dict[str, Any] | None = None,
        cuerpo: BaseModel | None = None,
        reintentar: bool = False,
        cabeceras: dict[str, str] | None = None,
    ) -> Any:
        headers = {"X-API-Key": self._clave, **(cabeceras or {})}
        params = {k: v for k, v in (params or {}).items() if v is not None}
        json = cuerpo.model_dump(mode="json") if cuerpo is not None else None
        intentos = self.reintentos + 1 if reintentar else 1
        for intento in range(intentos):
            ultimo = intento == intentos - 1
            try:
                r = self._http.request(metodo, self._url + ruta, params=params, json=json, headers=headers)
            except httpx.TransportError as e:
                if ultimo:
                    raise ErpNoDisponible(0, f"error de red: {e}") from e
            else:
                if r.status_code in _REINTENTABLES and not ultimo:
                    pass
                elif r.is_error:
                    detalle = _detalle(r)
                    clase = _POR_STATUS.get(r.status_code, ErpNoDisponible if r.status_code >= 500 else ErpError)
                    raise clase(r.status_code, detalle)
                else:
                    return None if r.status_code == 204 else r.json()
            time.sleep(self.espera_base * 2**intento)
        raise AssertionError("inalcanzable")

    def _get(self, ruta: str, modelo: type[T] | Any, **params) -> T:
        return TypeAdapter(modelo).validate_python(self._pedir("GET", ruta, params=params, reintentar=True))

    def _post(self, ruta: str, cuerpo: BaseModel, modelo: type[T], clave_idempotencia: str | None) -> T:
        cab = {"Idempotency-Key": clave_idempotencia or uuid.uuid4().hex}
        return modelo.model_validate(self._pedir("POST", ruta, cuerpo=cuerpo, reintentar=True, cabeceras=cab))

    # ---- Clientes ----
    def buscar_clientes(self, *, telefono: str | None = None, cedula: str | None = None, nombre: str | None = None):
        return self._get("/clientes", list[ClienteResumen], telefono=telefono, cedula=cedula, nombre=nombre)

    def cliente(self, cliente_id: int) -> ClienteResumen:
        return self._get(f"/clientes/{cliente_id}", ClienteResumen)

    def estado_cuenta(self, cliente_id: int) -> EstadoCuenta:
        return self._get(f"/clientes/{cliente_id}/estado-cuenta", EstadoCuenta)

    def servicio(self, cliente_id: int) -> Servicio:
        return self._get(f"/clientes/{cliente_id}/servicio", Servicio)

    # ---- Planes y cobertura ----
    def planes(self) -> list[Plan]:
        return self._get("/planes", list[Plan])

    def cobertura(self, *, latitud: float | None = None, longitud: float | None = None, sector: str | None = None):
        return self._get("/cobertura", Cobertura, latitud=latitud, longitud=longitud, sector=sector)

    # ---- Pagos ----
    def buscar_pagos(
        self, *, banco: str | None = None, nro_transaccion: str | None = None, cliente_id: int | None = None
    ) -> list[Pago]:
        return self._get("/pagos", list[Pago], banco=banco, nro_transaccion=nro_transaccion, cliente_id=cliente_id)

    def registrar_pago(self, pago: PagoIn, *, clave_idempotencia: str | None = None) -> Pago:
        return self._post("/pagos", pago, Pago, clave_idempotencia)

    def decidir_pago(self, pago_id: int, decision: DecisionPago) -> Pago:
        """Sin reintentos: si la red falla a mitad, el 409 al repetir indicaría que ya se decidió."""
        return Pago.model_validate(self._pedir("PATCH", f"/pagos/{pago_id}", cuerpo=decision))

    # ---- Soporte ----
    def crear_ticket(self, ticket: TicketIn, *, clave_idempotencia: str | None = None) -> Ticket:
        return self._post("/tickets", ticket, Ticket, clave_idempotencia)

    def ver_ticket(self, ticket_id: int) -> Ticket:
        return self._get(f"/tickets/{ticket_id}", Ticket)

    def incidentes(self, zona: str | None = None) -> list[Incidente]:
        return self._get("/incidentes", list[Incidente], zona=zona)

    # ---- Ventas ----
    def crear_prospecto(self, prospecto: ProspectoIn, *, clave_idempotencia: str | None = None) -> Prospecto:
        return self._post("/prospectos", prospecto, Prospecto, clave_idempotencia)

    def horarios_instalacion(self, zona: str, desde: date | None = None) -> list[HorarioInstalacion]:
        return self._get("/instalaciones/disponibilidad", list[HorarioInstalacion], zona=zona,
                         desde=desde.isoformat() if desde else None)

    def crear_orden(self, orden: OrdenInstalacionIn, *, clave_idempotencia: str | None = None) -> OrdenInstalacion:
        return self._post("/ordenes-instalacion", orden, OrdenInstalacion, clave_idempotencia)

    # ---- Usuarios y auditoría ----
    def usuario_actual(self, jwt_usuario: str) -> UsuarioERP:
        datos = self._pedir("GET", "/usuarios/me", reintentar=True, cabeceras={"Authorization": f"Bearer {jwt_usuario}"})
        return UsuarioERP.model_validate(datos)

    def auditar(self, registro: AuditoriaIn, *, clave_idempotencia: str | None = None) -> Auditoria:
        return self._post("/auditoria", registro, Auditoria, clave_idempotencia)


def _detalle(r: httpx.Response) -> str:
    """Entiende los dos formatos de error: el del contrato `{"detail": ...}` y el del ERP real
    `{"error": {"code", "message", "details"}}`."""
    try:
        cuerpo = r.json()
    except ValueError:
        return r.text[:300]
    if not isinstance(cuerpo, dict):
        return r.text[:300]
    error = cuerpo.get("error")
    if isinstance(error, dict):
        mensaje = error.get("message") or error.get("code") or r.text
        return str(mensaje)[:300]
    d = cuerpo.get("detail", r.text)
    return d if isinstance(d, str) else str(d)[:300]


# ---------- Un cliente por tenant ----------

FabricaErp = Callable[[Tenant], ClienteErp]


@lru_cache(maxsize=256)
def _cliente(url: str, clave: str) -> ClienteErp:
    return ClienteErp(url, clave)


def erp_de_tenant(tenant: Tenant) -> ClienteErp:
    if not tenant.erp_configurado:
        raise ErpNoConfigurado(f"El tenant {tenant.slug} no tiene el ERP configurado (erp_url y erp_clave)")
    return _cliente(tenant.erp_url, descifrar(tenant.erp_clave_cifrada))


def get_fabrica_erp() -> FabricaErp:
    """Dependencia de FastAPI; los tests la reemplazan por un ERP simulado."""
    return erp_de_tenant
