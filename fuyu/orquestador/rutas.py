"""Bandeja de conversaciones que pasaron a una persona del ISP (la usa el ERP o su panel)."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from fuyu.nucleo.db import get_db
from fuyu.nucleo.modelos import Contacto, Tenant
from fuyu.nucleo.seguridad import tenant_actual
from fuyu.nucleo.tiempo import obtener_ahora
from fuyu.orquestador import traspaso

router = APIRouter(prefix="/conversaciones", tags=["conversaciones"])


class ConversacionOut(BaseModel):
    contacto_id: int
    telefono: str
    nombre: str | None
    modo: str
    motivo: str | None
    desde: datetime | None
    agente_activo: str | None


def _out(c: Contacto) -> ConversacionOut:
    return ConversacionOut(contacto_id=c.id, telefono=c.telefono, nombre=c.nombre, modo=c.modo, motivo=c.traspaso_motivo,
                           desde=c.traspaso_en, agente_activo=c.agente_activo)


def _contacto(db: Session, tenant: Tenant, contacto_id: int) -> Contacto:
    c = db.scalar(select(Contacto).where(Contacto.id == contacto_id, Contacto.tenant_id == tenant.id))
    if c is None:
        raise HTTPException(404, "Conversación no encontrada")
    return c


@router.get("/humano", response_model=list[ConversacionOut])
def bandeja(db: Session = Depends(get_db), tenant: Tenant = Depends(tenant_actual)):
    """Conversaciones en espera de una persona, de la más antigua a la más reciente."""
    return [_out(c) for c in traspaso.en_bandeja(db, tenant.id)]


@router.post("/{contacto_id}/tomar", response_model=ConversacionOut)
def tomar(contacto_id: int, db: Session = Depends(get_db), tenant: Tenant = Depends(tenant_actual),
          ahora: datetime = Depends(obtener_ahora)):
    """Una persona decide atender el chat: el bot deja de responder."""
    c = _contacto(db, tenant, contacto_id)
    if c.modo != "humano":
        traspaso.pasar_a_humano(db, c, "Tomada manualmente por el personal", ahora)
    return _out(c)


@router.post("/{contacto_id}/liberar", response_model=ConversacionOut)
def liberar(contacto_id: int, db: Session = Depends(get_db), tenant: Tenant = Depends(tenant_actual)):
    """La persona terminó: el bot vuelve a atender el chat."""
    c = _contacto(db, tenant, contacto_id)
    traspaso.liberar(db, c)
    return _out(c)
