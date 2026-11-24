"""Leads: funciones de servicio (usadas por el agente) y endpoints de admin del tenant.

Un lead son los datos comerciales de un Contacto. Todo teléfono pasa por normalizar_telefono
antes de crear o buscar, para no duplicar clientes. Toda consulta filtra por tenant.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from fuyu.agentes.ventas.modelos import Lead
from fuyu.agentes.ventas.schemas import Etapa, LeadIn, LeadOut
from fuyu.nucleo.contactos import obtener_o_crear_contacto
from fuyu.nucleo.db import get_db
from fuyu.nucleo.modelos import Contacto, Tenant
from fuyu.nucleo.seguridad import requiere_agente
from fuyu.nucleo.telefonos import TelefonoInvalido, normalizar_telefono


def buscar_lead(db: Session, tenant_id: int, telefono: str) -> Lead | None:
    return db.scalar(
        select(Lead)
        .join(Contacto, Lead.contacto_id == Contacto.id)
        .where(Lead.tenant_id == tenant_id, Contacto.telefono == normalizar_telefono(telefono))
    )


def obtener_o_crear_lead(db: Session, tenant_id: int, telefono: str) -> Lead:
    """Seguro ante dos mensajes simultáneos del mismo número (ON CONFLICT DO NOTHING)."""
    contacto = obtener_o_crear_contacto(db, tenant_id, telefono)
    db.execute(
        insert(Lead).values(tenant_id=tenant_id, contacto_id=contacto.id).on_conflict_do_nothing(
            index_elements=["contacto_id"]
        )
    )
    return db.scalar(select(Lead).where(Lead.contacto_id == contacto.id))


router = APIRouter(prefix="/leads", tags=["leads"])


@router.get("", response_model=list[LeadOut])
def listar(
    etapa: Etapa | None = None,
    telefono: str | None = None,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(requiere_agente("ventas")),
):
    q = select(Lead).where(Lead.tenant_id == tenant.id).order_by(Lead.actualizado.desc())
    if etapa:
        q = q.where(Lead.etapa == etapa)
    if telefono:
        try:
            tel = normalizar_telefono(telefono)
        except TelefonoInvalido as e:
            raise HTTPException(422, str(e)) from e
        q = q.join(Contacto, Lead.contacto_id == Contacto.id).where(Contacto.telefono == tel)
    return db.scalars(q).all()


@router.get("/{lead_id}", response_model=LeadOut)
def ver(lead_id: int, db: Session = Depends(get_db), tenant: Tenant = Depends(requiere_agente("ventas"))):
    lead = db.scalar(select(Lead).where(Lead.id == lead_id, Lead.tenant_id == tenant.id))
    if lead is None:
        raise HTTPException(404, "Lead no encontrado")
    return lead


@router.post("", response_model=LeadOut, status_code=status.HTTP_201_CREATED)
def crear_o_actualizar(
    datos: LeadIn, db: Session = Depends(get_db), tenant: Tenant = Depends(requiere_agente("ventas"))
):
    """Crea el lead o, si el teléfono ya existe (en cualquier formato), completa los campos enviados."""
    lead = obtener_o_crear_lead(db, tenant.id, datos.telefono)
    for campo, valor in datos.model_dump(exclude={"telefono", "nombre"}, exclude_none=True).items():
        setattr(lead, campo, valor)
    if datos.nombre is not None:
        lead.contacto.nombre = datos.nombre
    db.commit()
    db.refresh(lead)
    return lead
