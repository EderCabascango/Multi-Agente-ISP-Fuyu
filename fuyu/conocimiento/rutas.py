"""Documentos del ISP (políticas, planes, promociones, manuales) que alimentan las respuestas de los agentes."""

from datetime import datetime

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from fuyu.conocimiento import busqueda, ingesta
from fuyu.conocimiento.modelos import Documento
from fuyu.nucleo.config import get_settings
from fuyu.nucleo.db import get_db
from fuyu.nucleo.modelos import Tenant
from fuyu.nucleo.seguridad import tenant_actual
from fuyu.orquestador import llm_de_plataforma

router = APIRouter(prefix="/documentos", tags=["conocimiento"])


def get_embeber() -> ingesta.Embeber:
    """Dependencia de FastAPI; los tests la reemplazan por embeddings falsos."""
    llm = llm_de_plataforma()
    if llm is None:
        raise HTTPException(503, "El LLM no está configurado (falta OPENAI_API_KEY)")
    return llm.embeber


class DocumentoOut(BaseModel):
    model_config = {"from_attributes": True}

    id: int
    nombre: str
    version: int
    activo: bool
    tipo: str
    paginas: int | None
    fragmentos: int
    creado: datetime


class SubidaOut(BaseModel):
    documento: DocumentoOut
    reemplazo: bool
    sin_cambios: bool


class PasajeOut(BaseModel):
    cita: str
    similitud: float
    texto: str


@router.post("", response_model=SubidaOut, status_code=status.HTTP_201_CREATED)
def subir(
    response: Response,
    archivo: UploadFile = File(description="PDF, MD o TXT"),
    nombre: str | None = Form(default=None, description="Por defecto, el nombre del archivo. Mismo nombre = nueva versión"),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(tenant_actual),
    embeber: ingesta.Embeber = Depends(get_embeber),
):
    """Sube un documento. Si ya existe uno con el mismo nombre se crea una versión nueva y la anterior queda inactiva
    (un plan reemplazado deja de citarse). Subir el mismo contenido otra vez no hace nada."""
    max_bytes = get_settings().conocimiento_max_bytes
    contenido = archivo.file.read(max_bytes + 1)
    try:
        r = ingesta.ingestar(db, tenant, nombre or archivo.filename or "", contenido, embeber, max_bytes)
    except ingesta.DocumentoInvalido as e:
        raise HTTPException(422, str(e)) from e
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(502, "El proveedor de embeddings falló; reintente en unos minutos") from e
    if r.sin_cambios:
        response.status_code = status.HTTP_200_OK
    return SubidaOut(documento=r.documento, reemplazo=r.reemplazo, sin_cambios=r.sin_cambios)


@router.get("", response_model=list[DocumentoOut])
def listar(solo_activos: bool = True, db: Session = Depends(get_db), tenant: Tenant = Depends(tenant_actual)):
    q = select(Documento).where(Documento.tenant_id == tenant.id).order_by(Documento.nombre, Documento.version.desc())
    if solo_activos:
        q = q.where(Documento.activo.is_(True))
    return db.scalars(q).all()


@router.delete("/{documento_id}", status_code=status.HTTP_204_NO_CONTENT)
def desactivar(documento_id: int, db: Session = Depends(get_db), tenant: Tenant = Depends(tenant_actual)):
    """El documento deja de usarse en las respuestas (se conserva para auditoría)."""
    d = db.scalar(select(Documento).where(Documento.id == documento_id, Documento.tenant_id == tenant.id))
    if d is None:
        raise HTTPException(404, "Documento no encontrado")
    if d.activo:
        d.activo = False
        d.desactivado = datetime.now().astimezone()
        db.commit()


@router.get("/buscar", response_model=list[PasajeOut])
def probar_busqueda(
    q: str = Query(min_length=3, max_length=300),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(tenant_actual),
    embeber: ingesta.Embeber = Depends(get_embeber),
):
    """Qué encontraría un agente con esa pregunta: sirve para revisar que los documentos respondan lo esperado."""
    pasajes = busqueda.buscar(db, tenant.id, q, embeber, umbral=get_settings().conocimiento_umbral)
    return [PasajeOut(cita=p.cita(), similitud=p.similitud, texto=p.texto) for p in pasajes]
