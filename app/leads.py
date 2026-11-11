"""Endpoints mínimos de leads (para poder crear citas desde la API). El bot los crea solo en la Fase 3."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Lead
from app.schemas import Etapa, LeadIn, LeadOut
from app.security import requiere_admin

router = APIRouter(prefix="/leads", tags=["leads"], dependencies=[Depends(requiere_admin)])


@router.get("", response_model=list[LeadOut])
def listar(etapa: Etapa | None = None, db: Session = Depends(get_db)):
    q = select(Lead).order_by(Lead.actualizado.desc())
    if etapa:
        q = q.where(Lead.etapa == etapa)
    return db.scalars(q).all()


@router.get("/{lead_id}", response_model=LeadOut)
def ver(lead_id: int, db: Session = Depends(get_db)):
    lead = db.get(Lead, lead_id)
    if lead is None:
        raise HTTPException(404, "Lead no encontrado")
    return lead


@router.post("", response_model=LeadOut, status_code=status.HTTP_201_CREATED)
def crear_o_actualizar(datos: LeadIn, db: Session = Depends(get_db)):
    """Crea el lead o, si el teléfono ya existe, completa los campos enviados."""
    lead = db.scalar(select(Lead).where(Lead.telefono == datos.telefono))
    if lead is None:
        lead = Lead(telefono=datos.telefono)
        db.add(lead)
    for campo, valor in datos.model_dump(exclude={"telefono"}, exclude_none=True).items():
        setattr(lead, campo, valor)
    db.commit()
    db.refresh(lead)
    return lead
