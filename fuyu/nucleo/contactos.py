from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from fuyu.nucleo.modelos import Contacto
from fuyu.nucleo.telefonos import normalizar_telefono


def buscar_contacto(db: Session, tenant_id: int, telefono: str) -> Contacto | None:
    return db.scalar(
        select(Contacto).where(Contacto.tenant_id == tenant_id, Contacto.telefono == normalizar_telefono(telefono))
    )


def obtener_o_crear_contacto(db: Session, tenant_id: int, telefono: str) -> Contacto:
    """Seguro ante dos mensajes simultáneos del mismo número (ON CONFLICT DO NOTHING)."""
    tel = normalizar_telefono(telefono)
    db.execute(
        insert(Contacto)
        .values(tenant_id=tenant_id, telefono=tel)
        .on_conflict_do_nothing(index_elements=["tenant_id", "telefono"])
    )
    return db.scalar(select(Contacto).where(Contacto.tenant_id == tenant_id, Contacto.telefono == tel))
