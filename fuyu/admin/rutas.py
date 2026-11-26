"""Operación de la plataforma por el superadmin (ADMIN_API_KEY): ISPs, módulos contratados, WhatsApp y claves."""

import secrets
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from fuyu.agentes import IMPLEMENTADOS
from fuyu.cola import ColaRedis, get_cola
from fuyu.cola.mensajes import clave_cliente
from fuyu.nucleo.db import get_db
from fuyu.nucleo.modelos import ClaveApi, Tenant
from fuyu.nucleo.secretos import cifrar
from fuyu.nucleo.seguridad import generar_clave, requiere_superadmin

router = APIRouter(prefix="/admin", tags=["admin de plataforma"], dependencies=[Depends(requiere_superadmin)])


def _agentes_validos(agentes: list[str]) -> list[str]:
    desconocidos = [a for a in agentes if a not in IMPLEMENTADOS]
    if desconocidos:
        raise ValueError(f"Módulos desconocidos: {', '.join(desconocidos)}. Disponibles: {', '.join(IMPLEMENTADOS)}")
    return sorted(set(agentes))


Agentes = Annotated[list[str], AfterValidator(_agentes_validos)]


class TenantIn(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$", description="Identificador corto: minúsculas, números y guiones")
    nombre: str = Field(min_length=2, max_length=120)
    agentes: Agentes = []


def _zona_valida(z: str) -> str:
    try:
        ZoneInfo(z)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ValueError(f"Zona horaria desconocida: {z!r} (use nombres IANA como America/Guayaquil)") from e
    return z


ZonaHoraria = Annotated[str, AfterValidator(_zona_valida)]


class CuentaPago(BaseModel):
    banco: str = Field(min_length=2, max_length=60)
    cuenta: str = Field(min_length=4, max_length=40, description="Número de cuenta; se compara por sus últimos dígitos")
    titular: str | None = Field(default=None, max_length=120)


class TenantUpdate(BaseModel):
    nombre: str | None = Field(default=None, min_length=2, max_length=120)
    activo: bool | None = None
    agentes: Agentes | None = None
    whatsapp_phone_number_id: str | None = Field(default=None, pattern=r"^\d{5,32}$")
    whatsapp_token: str | None = Field(default=None, min_length=10, description="Se guarda cifrado y no se vuelve a mostrar")
    erp_url: str | None = Field(default=None, pattern=r"^https?://\S+$", max_length=300, description="Base de la API REST del ERP")
    erp_clave: str | None = Field(default=None, min_length=8, description="Se guarda cifrada y no se vuelve a mostrar")
    erp_webhook_secreto: str | None = Field(default=None, min_length=16, description="Firma de los eventos del ERP; se guarda cifrado")
    cuentas_pago: list[CuentaPago] | None = None
    plantilla_pago_aprobado: str | None = Field(default=None, pattern=r"^[a-z0-9_]{1,100}$",
                                                description="Nombre de la plantilla aprobada en Meta; {{1}} = monto")
    plantilla_pago_rechazado: str | None = Field(default=None, pattern=r"^[a-z0-9_]{1,100}$",
                                                 description="Nombre de la plantilla aprobada en Meta; {{1}} = motivo")
    plantilla_idioma: str | None = Field(default=None, pattern=r"^[a-z]{2}(_[A-Z]{2})?$", description="p. ej. es o es_EC")
    plantilla_codigo_verificacion: str | None = Field(
        default=None, pattern=r"^[a-z0-9_]{1,100}$",
        description="Plantilla de autenticación aprobada en Meta; {{1}} = código. Hace falta para verificar al titular "
                    "cuando no ha escrito en las últimas 24 h")
    zona_horaria: ZonaHoraria | None = Field(default=None, description="Nombre IANA, p. ej. America/Guayaquil")
    pais: str | None = Field(default=None, pattern=r"^[A-Z]{2}$", description="ISO 3166-1 alfa-2, p. ej. EC")
    limite_tokens_mes: int | None = Field(default=None, ge=0, description="Tope mensual de tokens del LLM; null = sin límite")
    politica_privacidad_url: str | None = Field(default=None, pattern=r"^https://\S+$", max_length=300)
    traspaso_webhook_url: str | None = Field(default=None, pattern=r"^https?://\S+$", max_length=300,
                                             description="Se le avisa (POST firmado) cuando una conversación pasa a una persona")


class TenantOut(BaseModel):
    model_config = {"from_attributes": True}

    id: int
    slug: str
    nombre: str
    activo: bool
    agentes: list[str]
    ics_token: str
    whatsapp_phone_number_id: str | None
    whatsapp_configurado: bool
    erp_url: str | None
    erp_configurado: bool
    erp_webhook_configurado: bool
    cuentas_pago: list[CuentaPago]
    zona_horaria: str
    pais: str
    plantilla_pago_aprobado: str | None
    plantilla_pago_rechazado: str | None
    plantilla_idioma: str
    plantilla_codigo_verificacion: str | None
    limite_tokens_mes: int | None
    politica_privacidad_url: str | None
    traspaso_webhook_url: str | None
    creado: datetime


class ClaveIn(BaseModel):
    nombre: str = Field(min_length=2, max_length=80, examples=["ERP producción"])


class ClaveOut(BaseModel):
    model_config = {"from_attributes": True}

    id: int
    nombre: str
    prefijo: str
    creada: datetime
    revocada: datetime | None


class ClaveCreada(ClaveOut):
    clave: str = Field(description="Se muestra solo esta vez; guárdela en un lugar seguro")


def _tenant(db: Session, tenant_id: int) -> Tenant:
    t = db.get(Tenant, tenant_id)
    if t is None:
        raise HTTPException(404, "Tenant no encontrado")
    return t


@router.get("/tenants", response_model=list[TenantOut])
def listar(db: Session = Depends(get_db)):
    return db.scalars(select(Tenant).order_by(Tenant.id)).all()


@router.post("/tenants", response_model=TenantOut, status_code=status.HTTP_201_CREATED)
def crear(datos: TenantIn, db: Session = Depends(get_db)):
    t = Tenant(slug=datos.slug, nombre=datos.nombre, agentes=datos.agentes, ics_token=secrets.token_urlsafe(32))
    db.add(t)
    try:
        db.commit()
    except IntegrityError as e:
        db.rollback()
        raise HTTPException(409, f"Ya existe un tenant con el slug '{datos.slug}'") from e
    return t


@router.get("/tenants/{tenant_id}", response_model=TenantOut)
def ver(tenant_id: int, db: Session = Depends(get_db)):
    return _tenant(db, tenant_id)


@router.patch("/tenants/{tenant_id}", response_model=TenantOut)
def actualizar(tenant_id: int, datos: TenantUpdate, db: Session = Depends(get_db)):
    t = _tenant(db, tenant_id)
    cambios = datos.model_dump(exclude_unset=True)
    token = cambios.pop("whatsapp_token", None)
    erp_clave = cambios.pop("erp_clave", None)
    secreto_eventos = cambios.pop("erp_webhook_secreto", None)
    for campo, valor in cambios.items():
        setattr(t, campo, valor)
    if token is not None:
        t.whatsapp_token_cifrado = cifrar(token)
    if erp_clave is not None:
        t.erp_clave_cifrada = cifrar(erp_clave)
    if secreto_eventos is not None:
        t.erp_webhook_secreto_cifrado = cifrar(secreto_eventos)
    try:
        db.commit()
    except IntegrityError as e:
        db.rollback()
        raise HTTPException(409, "Ese número de WhatsApp ya pertenece a otro tenant") from e
    return t


@router.post("/tenants/{tenant_id}/rotar-ics", response_model=TenantOut)
def rotar_ics(tenant_id: int, db: Session = Depends(get_db)):
    """Invalida el link del calendario iCal anterior y genera uno nuevo."""
    t = _tenant(db, tenant_id)
    t.ics_token = secrets.token_urlsafe(32)
    db.commit()
    return t


@router.get("/tenants/{tenant_id}/claves", response_model=list[ClaveOut])
def listar_claves(tenant_id: int, db: Session = Depends(get_db)):
    _tenant(db, tenant_id)
    return db.scalars(select(ClaveApi).where(ClaveApi.tenant_id == tenant_id).order_by(ClaveApi.id)).all()


@router.post("/tenants/{tenant_id}/claves", response_model=ClaveCreada, status_code=status.HTTP_201_CREATED)
def crear_clave(tenant_id: int, datos: ClaveIn, db: Session = Depends(get_db)):
    _tenant(db, tenant_id)
    clave, prefijo, hash_ = generar_clave()
    registro = ClaveApi(tenant_id=tenant_id, nombre=datos.nombre, prefijo=prefijo, hash=hash_)
    db.add(registro)
    db.commit()
    return ClaveCreada(
        id=registro.id, nombre=registro.nombre, prefijo=prefijo, creada=registro.creada, revocada=None, clave=clave
    )


@router.delete("/tenants/{tenant_id}/claves/{clave_id}", status_code=204)
def revocar_clave(tenant_id: int, clave_id: int, db: Session = Depends(get_db)):
    c = db.scalar(select(ClaveApi).where(ClaveApi.id == clave_id, ClaveApi.tenant_id == tenant_id))
    if c is None:
        raise HTTPException(404, "Clave no encontrada")
    if c.revocada is None:
        c.revocada = func.now()
        db.commit()


# ---------- Cola de mensajes ----------

def _cola(cola: ColaRedis | None = Depends(get_cola)) -> ColaRedis:
    if cola is None:
        raise HTTPException(503, "La cola no está configurada (falta REDIS_URL)")
    return cola


@router.get("/cola")
def estado_cola(cola: ColaRedis = Depends(_cola)):
    """Mensajes pendientes, en proceso y muertos (agotaron sus intentos y esperan revisión)."""
    return {**cola.estado(), "ultimos_muertos": [{"intentos": m["intentos"], "error": m.get("error")}
                                                  for m in cola.muertos(10)]}


@router.post("/cola/muertos/reencolar")
def reencolar_muertos(cola: ColaRedis = Depends(_cola)):
    """Devuelve los mensajes muertos a la cola, una vez corregida la causa del fallo."""
    return {"reencolados": cola.reencolar_muertos(clave_cliente)}
