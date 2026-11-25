"""Medición del consumo del LLM por ISP y su límite mensual."""

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from fuyu.nucleo.modelos import Tenant
from fuyu.orquestador.llm import ModeloLLM, RespuestaLLM, Tamano
from fuyu.orquestador.modelos import UsoLlm


class MedidorLLM:
    """Envuelve al modelo y suma los tokens de un mensaje; el Orquestador lo registra al terminar."""

    def __init__(self, llm: ModeloLLM):
        self._llm = llm
        self.tokens_entrada = self.tokens_salida = self.llamadas = 0

    def completar(self, *, tamano: Tamano, mensajes: list[dict[str, Any]], herramientas=None, json_estricto=False) -> RespuestaLLM:
        r = self._llm.completar(tamano=tamano, mensajes=mensajes, herramientas=herramientas, json_estricto=json_estricto)
        self.tokens_entrada += r.tokens_entrada
        self.tokens_salida += r.tokens_salida
        self.llamadas += 1
        return r

    def transcribir(self, contenido: bytes, mime: str) -> str:
        return self._llm.transcribir(contenido, mime)

    def embeber(self, textos: list[str]) -> list[list[float]]:
        return self._llm.embeber(textos)


def periodo(ahora: datetime) -> str:
    return f"{ahora:%Y-%m}"


def registrar(db: Session, tenant_id: int, ahora: datetime, m: MedidorLLM, mensajes: int = 1) -> None:
    """Suma el consumo al acumulado del mes (atómico, seguro con varios workers)."""
    if not m.llamadas and not mensajes:
        return
    t = insert(UsoLlm).values(tenant_id=tenant_id, periodo=periodo(ahora), tokens_entrada=m.tokens_entrada,
                              tokens_salida=m.tokens_salida, llamadas=m.llamadas, mensajes=mensajes)
    db.execute(t.on_conflict_do_update(
        constraint="uq_uso_llm_tenant_periodo",
        set_={"tokens_entrada": UsoLlm.tokens_entrada + t.excluded.tokens_entrada,
              "tokens_salida": UsoLlm.tokens_salida + t.excluded.tokens_salida,
              "llamadas": UsoLlm.llamadas + t.excluded.llamadas, "mensajes": UsoLlm.mensajes + t.excluded.mensajes}))
    db.commit()


def consumo(db: Session, tenant_id: int, ahora: datetime) -> UsoLlm | None:
    return db.scalar(select(UsoLlm).where(UsoLlm.tenant_id == tenant_id, UsoLlm.periodo == periodo(ahora)))


def excede_limite(db: Session, tenant: Tenant, ahora: datetime) -> bool:
    if tenant.limite_tokens_mes is None:
        return False
    u = consumo(db, tenant.id, ahora)
    return u is not None and u.tokens_entrada + u.tokens_salida >= tenant.limite_tokens_mes
