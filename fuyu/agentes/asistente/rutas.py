"""Chat del asistente interno: lo llama el ERP (con la clave del ISP) en nombre de una persona (con su JWT)."""

import logging

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from fuyu.agentes.asistente.modelos import AsistenteTurno
from fuyu.agentes.asistente.prompt import PROMPT
from fuyu.erp.cliente import ErpError, ErpNoAutorizado, ErpNoConfigurado, FabricaErp, get_fabrica_erp
from fuyu.gateway import Contexto, ToolGateway
from fuyu.nucleo.config import get_settings
from fuyu.nucleo.db import get_db
from fuyu.nucleo.modelos import Tenant
from fuyu.nucleo.seguridad import requiere_agente
from fuyu.orquestador import llm_de_plataforma, trazas
from fuyu.orquestador.agente_llm import ejecutar_agente
from fuyu.orquestador.prompts_base import REGLAS_COMUNES

log = logging.getLogger(__name__)
router = APIRouter(prefix="/asistente", tags=["asistente interno"])

TURNOS_DE_MEMORIA = 8
SIN_RESPUESTA = "No pude responder eso con la información que tengo disponible. Intente reformular la pregunta."


def get_llm():
    """Dependencia de FastAPI; los tests la reemplazan por un modelo falso."""
    llm = llm_de_plataforma()
    if llm is None:
        raise HTTPException(503, "El LLM no está configurado (falta OPENAI_API_KEY)")
    return llm


class ChatIn(BaseModel):
    mensaje: str = Field(min_length=1, max_length=2000)
    sesion: str = Field(default="principal", min_length=1, max_length=64, pattern=r"^[\w.-]+$",
                        description="Una por conversación abierta en el widget; la memoria es por sesión")


class FuenteOut(BaseModel):
    tipo: str
    cita: str | None = None
    registro: str | None = None
    consulta: str | None = None


class ChatOut(BaseModel):
    id: int
    respuesta: str
    fuentes: list[FuenteOut]


class ValoracionIn(BaseModel):
    valoracion: int = Field(description="1 = útil, -1 = no útil")
    comentario: str | None = Field(default=None, max_length=500)


def _usuario(erp, jwt: str | None):
    if not jwt:
        raise HTTPException(401, "Falta el Authorization con el JWT del usuario del ERP")
    try:
        return erp.usuario_actual(jwt.removeprefix("Bearer ").strip())
    except ErpNoAutorizado as e:
        raise HTTPException(401, "El ERP no reconoce al usuario") from e
    except ErpError as e:
        raise HTTPException(502, "No se pudo validar al usuario con el ERP") from e


def _erp(tenant: Tenant, fabrica: FabricaErp):
    try:
        return fabrica(tenant)
    except ErpNoConfigurado as e:
        raise HTTPException(409, str(e)) from e


@router.post("/chat", response_model=ChatOut)
def chat(
    datos: ChatIn,
    authorization: str | None = Header(default=None, description="Bearer <JWT del usuario del ERP>"),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(requiere_agente("asistente")),
    fabrica: FabricaErp = Depends(get_fabrica_erp),
    llm=Depends(get_llm),
):
    erp = _erp(tenant, fabrica)
    usuario = _usuario(erp, authorization)  # los permisos son los de esta persona, siempre consultados al ERP
    settings = get_settings()

    previos = db.scalars(select(AsistenteTurno).where(
        AsistenteTurno.tenant_id == tenant.id, AsistenteTurno.usuario_id == usuario.id,
        AsistenteTurno.sesion == datos.sesion).order_by(AsistenteTurno.id.desc()).limit(TURNOS_DE_MEMORIA)).all()
    historial = [m for t in reversed(previos)
                 for m in ({"role": "user", "content": t.pregunta}, {"role": "assistant", "content": t.respuesta})]

    conversacion = f"asistente-{usuario.id}-{datos.sesion}"[:64]
    gw = ToolGateway(db, Contexto(tenant=tenant, agente="asistente", conversacion=conversacion, usuario=usuario,
                                  embeber=llm.embeber), fabrica_erp=lambda _t: erp)
    sistema = (REGLAS_COMUNES.format(isp=tenant.nombre).split("REGLAS")[0] +
               PROMPT.format(isp=tenant.nombre, usuario=usuario.nombre, rol=usuario.rol))
    with trazas.traza(tenant_slug=tenant.slug, contacto_id=usuario.id, conversacion=conversacion,
                      entrada=datos.mensaje) as registrar:
        try:
            r = ejecutar_agente(llm, gw, sistema=sistema, historial=[*historial, {"role": "user", "content": datos.mensaje}],
                                max_pasos=settings.llm_max_pasos, con_traspaso=False)
            respuesta = r.texto or SIN_RESPUESTA
        except Exception as e:
            log.exception("Falló el asistente interno (tenant %s)", tenant.slug)
            db.rollback()
            raise HTTPException(502, "El asistente no pudo responder; reintente en unos minutos") from e
        registrar({"respuesta": respuesta, "rol": usuario.rol})

    # Las citas las arma la plataforma con lo que las herramientas realmente consultaron, no el modelo.
    vistas, fuentes = set(), []
    for f in gw.contexto.fuentes:
        clave = tuple(sorted(f.items()))
        if clave not in vistas:
            vistas.add(clave)
            fuentes.append(f)
    turno = AsistenteTurno(tenant_id=tenant.id, usuario_id=usuario.id, rol=usuario.rol[:40], sesion=datos.sesion,
                           pregunta=datos.mensaje, respuesta=respuesta, fuentes=fuentes)
    db.add(turno)
    db.commit()
    return ChatOut(id=turno.id, respuesta=respuesta, fuentes=fuentes)


@router.post("/respuestas/{turno_id}/valoracion", status_code=status.HTTP_204_NO_CONTENT)
def valorar(
    turno_id: int,
    datos: ValoracionIn,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(requiere_agente("asistente")),
    fabrica: FabricaErp = Depends(get_fabrica_erp),
):
    """Pulgar arriba o abajo de quien recibió la respuesta (nadie más puede valorarla)."""
    if datos.valoracion not in (1, -1):
        raise HTTPException(422, "La valoración es 1 (útil) o -1 (no útil)")
    usuario = _usuario(_erp(tenant, fabrica), authorization)
    t = db.scalar(select(AsistenteTurno).where(AsistenteTurno.id == turno_id, AsistenteTurno.tenant_id == tenant.id,
                                               AsistenteTurno.usuario_id == usuario.id))
    if t is None:
        raise HTTPException(404, "Respuesta no encontrada")
    t.valoracion, t.comentario = datos.valoracion, datos.comentario
    db.commit()
