"""Derechos del titular de los datos (Ley Orgánica de Protección de Datos Personales): acceso y supresión.

Los datos del cliente en el ERP son del ISP y no se tocan desde aquí: esto cubre lo que guarda la plataforma
(conversaciones, comprobantes, datos comerciales) para que el ISP pueda atender la solicitud de la persona.
"""

import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from fuyu.agentes.pagos.modelos import Comprobante
from fuyu.canales.whatsapp.modelos import Mensaje
from fuyu.gateway.modelos import LlamadaHerramienta
from fuyu.identidad.modelos import Verificacion
from fuyu.nucleo.db import get_db
from fuyu.nucleo.modelos import Contacto, Tenant
from fuyu.nucleo.seguridad import tenant_actual

log = logging.getLogger(__name__)
router = APIRouter(prefix="/contactos", tags=["privacidad"])


def _contacto(db: Session, tenant: Tenant, contacto_id: int) -> Contacto:
    c = db.scalar(select(Contacto).where(Contacto.id == contacto_id, Contacto.tenant_id == tenant.id))
    if c is None:
        raise HTTPException(404, "Contacto no encontrado")
    return c


@router.get("/{contacto_id}/datos")
def acceso(contacto_id: int, db: Session = Depends(get_db), tenant: Tenant = Depends(tenant_actual)):
    """Todo lo que la plataforma guarda de esta persona, para responder a una solicitud de acceso."""
    c = _contacto(db, tenant, contacto_id)
    mensajes = db.scalars(select(Mensaje).where(Mensaje.tenant_id == tenant.id, Mensaje.contacto_id == c.id)
                          .order_by(Mensaje.id)).all()
    comprobantes = db.scalars(select(Comprobante).where(Comprobante.tenant_id == tenant.id, Comprobante.contacto_id == c.id)
                              .order_by(Comprobante.id)).all()
    verificaciones = db.scalars(select(Verificacion).where(Verificacion.tenant_id == tenant.id, Verificacion.contacto_id == c.id)
                                .order_by(Verificacion.id)).all()
    return {
        "contacto": {"id": c.id, "telefono": c.telefono, "nombre": c.nombre, "creado": c.creado,
                     "aviso_privacidad_en": c.aviso_privacidad_en},
        # Lo que dijo ser quien escribió y cuándo se verificó (sin el id del cliente del ERP: ese dato es del ISP).
        "verificaciones": [{"nombre_declarado": v.nombre_declarado, "relacion": v.relacion,
                            "verificacion_basica": v.basica_en, "verificacion_fuerte": v.fuerte_en} for v in verificaciones],
        "mensajes": [{"direccion": m.direccion, "tipo": m.tipo, "texto": m.texto, "creado": m.creado} for m in mensajes],
        "comprobantes": [{"id": x.id, "estado": x.estado, "datos_leidos": x.extraido, "creado": x.creado,
                          "imagen_guardada": x.imagen is not None} for x in comprobantes],
    }


@router.delete("/{contacto_id}", status_code=status.HTTP_204_NO_CONTENT)
def supresion(contacto_id: int, db: Session = Depends(get_db), tenant: Tenant = Depends(tenant_actual)):
    """Borra a la persona y todo lo que cuelga de ella: mensajes, comprobantes (con su imagen) y datos comerciales.

    De la auditoría de herramientas se vacían los argumentos y detalles (pueden contener datos personales) pero se conserva
    el rastro de qué se hizo, sin identificar a nadie."""
    c = _contacto(db, tenant, contacto_id)
    db.execute(update(LlamadaHerramienta).where(LlamadaHerramienta.tenant_id == tenant.id,
                                                LlamadaHerramienta.contacto_id == c.id)
               .values(argumentos={}, detalle=None))
    db.delete(c)  # en cascada: mensajes, comprobantes, lead y citas
    db.commit()
    log.info("Contacto %s del tenant %s eliminado por solicitud del titular", contacto_id, tenant.slug)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
