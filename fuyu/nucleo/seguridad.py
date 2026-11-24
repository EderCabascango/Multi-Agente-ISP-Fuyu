"""Autenticación. Dos niveles:

- superadmin (ADMIN_API_KEY): opera la plataforma (crear tenants, claves). Solo /admin/*.
- tenant (clave de API propia del ISP): opera los datos de su ISP. Toda ruta de módulo parte de aquí.
"""

import hashlib
import secrets

from fastapi import Depends, HTTPException, Query, Security, status
from fastapi.security import APIKeyHeader
from sqlalchemy import select
from sqlalchemy.orm import Session

from fuyu.nucleo.config import get_settings
from fuyu.nucleo.db import get_db
from fuyu.nucleo.modelos import ClaveApi, Tenant

_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
PREFIJO_CLAVE = "fk_"


def hash_clave(clave: str) -> str:
    return hashlib.sha256(clave.encode()).hexdigest()


def generar_clave() -> tuple[str, str, str]:
    """(clave en claro, prefijo visible, hash). La clave en claro no se guarda."""
    secreto = secrets.token_urlsafe(32)
    clave = f"{PREFIJO_CLAVE}{secreto}"
    return clave, clave[:10], hash_clave(clave)


def requiere_superadmin(api_key: str | None = Security(_api_key_header)) -> None:
    esperado = get_settings().admin_api_key
    if not api_key or not secrets.compare_digest(api_key.encode(), esperado.encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "API key inválida o ausente")


def tenant_actual(api_key: str | None = Security(_api_key_header), db: Session = Depends(get_db)) -> Tenant:
    """El tenant dueño de la clave. Clave desconocida, revocada o tenant inactivo -> 401 (sin distinguir)."""
    tenant = None
    if api_key:
        tenant = db.scalar(
            select(Tenant)
            .join(ClaveApi, ClaveApi.tenant_id == Tenant.id)
            .where(ClaveApi.hash == hash_clave(api_key), ClaveApi.revocada.is_(None), Tenant.activo.is_(True))
        )
    if tenant is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "API key inválida o ausente")
    return tenant


def requiere_agente(nombre: str):
    """Dependencia para las rutas de un módulo: el tenant debe haberlo contratado."""

    def _verificar(tenant: Tenant = Depends(tenant_actual)) -> Tenant:
        if nombre not in (tenant.agentes or []):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"El módulo '{nombre}' no está habilitado para este ISP")
        return tenant

    return _verificar


def tenant_por_token_ics(token: str = Query(...), db: Session = Depends(get_db)) -> Tenant:
    tenant = db.scalar(select(Tenant).where(Tenant.ics_token == token, Tenant.activo.is_(True)))
    if tenant is None or "ventas" not in (tenant.agentes or []):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Token inválido")
    return tenant
