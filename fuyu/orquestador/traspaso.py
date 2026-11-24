"""Traspaso de una conversación a una persona y su regreso al bot."""

import logging
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from fuyu.nucleo.modelos import Contacto

log = logging.getLogger(__name__)

AVISO = ("Entiendo, mi estimado/a. Le voy a comunicar con una persona de nuestro equipo para que le ayude. "
         "Le escribirá por este mismo chat en cuanto pueda. 🙏")
AVISO_MOLESTO = ("Lamento mucho el inconveniente, mi estimado/a. Le comunico ahora mismo con una persona de nuestro "
                 "equipo para que lo resuelva. Le escribirá por este mismo chat. 🙏")


def pasar_a_humano(db: Session, contacto: Contacto, motivo: str, cuando: datetime) -> None:
    contacto.modo = "humano"
    contacto.traspaso_motivo = motivo[:300]
    contacto.traspaso_en = cuando
    db.commit()
    log.info("Conversación del contacto %s pasa a una persona: %s", contacto.id, motivo)


def liberar(db: Session, contacto: Contacto) -> None:
    contacto.modo = "bot"
    contacto.traspaso_motivo = None
    contacto.traspaso_en = None
    db.commit()


def en_bandeja(db: Session, tenant_id: int) -> list[Contacto]:
    return list(db.scalars(
        select(Contacto).where(Contacto.tenant_id == tenant_id, Contacto.modo == "humano")
        .order_by(Contacto.traspaso_en.asc().nulls_last(), Contacto.id)))
