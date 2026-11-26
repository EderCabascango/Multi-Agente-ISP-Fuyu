"""Traspaso de una conversación a una persona y su regreso al bot."""

import logging
from datetime import datetime

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from fuyu.nucleo.modelos import Contacto

log = logging.getLogger(__name__)

AVISO = ("Entiendo, mi estimado/a. Le voy a comunicar con una persona de nuestro equipo para que le ayude. "
         "Le escribirá por este mismo chat en cuanto pueda. 🙏")
AVISO_MOLESTO = ("Lamento mucho el inconveniente, mi estimado/a. Le comunico ahora mismo con una persona de nuestro "
                 "equipo para que lo resuelva. Le escribirá por este mismo chat. 🙏")


AVISO_REVISION = ("Dejé su caso anotado para que una persona de nuestro equipo lo revise. "
                  "Mientras tanto puedo seguir ayudándole. 🙏")


def anotar_para_revision(db: Session, contacto: Contacto, motivo: str, cuando: datetime) -> bool:
    """Deja el chat en la bandeja del personal SIN callar al bot. Devuelve True solo si no estaba anotado (para avisar una vez)."""
    nuevo = contacto.traspaso_en is None
    contacto.traspaso_motivo = motivo[:300]
    if nuevo:
        contacto.traspaso_en = cuando
    db.commit()
    log.info("Conversación del contacto %s queda para revisión de una persona: %s", contacto.id, motivo)
    return nuevo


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
        select(Contacto).where(Contacto.tenant_id == tenant_id,
                               or_(Contacto.modo == "humano", Contacto.traspaso_en.is_not(None)))
        .order_by(Contacto.traspaso_en.asc().nulls_last(), Contacto.id)))
