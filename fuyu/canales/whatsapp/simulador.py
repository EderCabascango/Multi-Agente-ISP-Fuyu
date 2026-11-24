"""POST /simular: conversa, como el tenant de la clave, con el agente sin WhatsApp real. Solo existe con ENTORNO=dev o test."""

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from fuyu.nucleo.db import get_db
from fuyu.nucleo.modelos import Tenant
from fuyu.nucleo.seguridad import tenant_actual
from fuyu.nucleo.telefonos import TelefonoInvalido, normalizar_telefono
from fuyu.nucleo.tiempo import obtener_ahora
from fuyu.agentes.base import Agente, get_agente
from fuyu.canales.whatsapp.cliente import ClienteSimulado
from fuyu.canales.whatsapp.mensajes import MensajeEntrante
from fuyu.canales.whatsapp.procesador import procesar_mensaje

router = APIRouter(tags=["simulación"])


class SimularIn(BaseModel):
    telefono: str = Field(examples=["0982892471"])
    texto: str | None = Field(default=None, examples=["Hola, probé el demo"])
    respuesta_id: str | None = Field(
        default=None, description="Para simular que el cliente tocó un botón o una fila de lista (su id)"
    )

    @model_validator(mode="after")
    def _algo(self):
        if not self.texto and not self.respuesta_id:
            raise ValueError("Envía 'texto' o 'respuesta_id'")
        return self


class RespuestaSimulada(BaseModel):
    legible: str
    mensaje: dict
    payload_meta: dict


class SimularOut(BaseModel):
    telefono: str
    respuestas: list[RespuestaSimulada]


@router.post("/simular", response_model=SimularOut)
def simular(
    datos: SimularIn,
    db: Session = Depends(get_db),
    agente: Agente = Depends(get_agente),
    ahora: datetime = Depends(obtener_ahora),
    tenant: Tenant = Depends(tenant_actual),
):
    try:
        tel = normalizar_telefono(datos.telefono)
    except TelefonoInvalido as e:
        raise HTTPException(422, str(e)) from e
    entrante = MensajeEntrante(
        message_id=f"sim-in-{uuid.uuid4().hex}",
        telefono=tel,
        tipo="interactive" if datos.respuesta_id else "text",
        texto=datos.texto or datos.respuesta_id,
        respuesta_id=datos.respuesta_id,
        recibido=ahora,
    )
    cliente = ClienteSimulado()
    respuestas = procesar_mensaje(db, tenant, entrante, agente, cliente) or []
    return SimularOut(
        telefono=tel,
        respuestas=[
            RespuestaSimulada(legible=r.legible(), mensaje=r.model_dump(), payload_meta=r.a_payload(tel))
            for r in respuestas
        ],
    )
