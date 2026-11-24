"""Leads: funciones de servicio (usadas por el webhook y el agente) y endpoints mínimos de admin.

Todo teléfono pasa por normalizar_telefono antes de crear o buscar, para no duplicar clientes.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from fuyu.nucleo.db import get_db
from fuyu.agentes.ventas.modelos import Lead
from fuyu.agentes.ventas.schemas import Etapa, LeadIn, LeadOut
from fuyu.nucleo.seguridad import requiere_admin
from fuyu.nucleo.telefonos import TelefonoInvalido, normalizar_telefono


def buscar_lead(db: Session, telefono: str) -> Lead | None:
    return db.scalar(select(Lead).where(Lead.telefono == normalizar_telefono(telefono)))


def obtener_o_crear_lead(db: Session, telefono: str) -> Lead:
    """Seguro ante dos mensajes simultáneos del mismo número (ON CONFLICT DO NOTHING)."""
    tel = normalizar_telefono(telefono)
    db.execute(insert(Lead).values(telefono=tel).on_conflict_do_nothing(index_elements=["telefono"]))
    return db.scalar(select(Lead).where(Lead.telefono == tel))


router = APIRouter(prefix="/leads", tags=["leads"], dependencies=[Depends(requiere_admin)])


@router.get("", response_model=list[LeadOut])
def listar(etapa: Etapa | None = None, telefono: str | None = None, db: Session = Depends(get_db)):
    q = select(Lead).order_by(Lead.actualizado.desc())
    if etapa:
        q = q.where(Lead.etapa == etapa)
    if telefono:
        try:
            q = q.where(Lead.telefono == normalizar_telefono(telefono))
        except TelefonoInvalido as e:
            raise HTTPException(422, str(e)) from e
    return db.scalars(q).all()


@router.get("/{lead_id}", response_model=LeadOut)
def ver(lead_id: int, db: Session = Depends(get_db)):
    lead = db.get(Lead, lead_id)
    if lead is None:
        raise HTTPException(404, "Lead no encontrado")
    return lead


@router.post("", response_model=LeadOut, status_code=status.HTTP_201_CREATED)
def crear_o_actualizar(datos: LeadIn, db: Session = Depends(get_db)):
    """Crea el lead o, si el teléfono ya existe (en cualquier formato), completa los campos enviados."""
    lead = obtener_o_crear_lead(db, datos.telefono)
    for campo, valor in datos.model_dump(exclude={"telefono"}, exclude_none=True).items():
        setattr(lead, campo, valor)
    db.commit()
    db.refresh(lead)
    return lead
