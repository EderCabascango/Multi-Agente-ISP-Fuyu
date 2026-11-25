"""Consumo del LLM por ISP y mes (para límites de costo y para la cuenta de cada ISP)."""

from sqlalchemy import BigInteger, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from fuyu.nucleo.db import Base, PorTenant


class UsoLlm(PorTenant, Base):
    __tablename__ = "uso_llm"
    __table_args__ = (UniqueConstraint("tenant_id", "periodo", name="uq_uso_llm_tenant_periodo"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    periodo: Mapped[str] = mapped_column(String(7))  # YYYY-MM
    tokens_entrada: Mapped[int] = mapped_column(BigInteger, default=0)
    tokens_salida: Mapped[int] = mapped_column(BigInteger, default=0)
    llamadas: Mapped[int] = mapped_column(Integer, default=0)
    mensajes: Mapped[int] = mapped_column(Integer, default=0)  # mensajes de clientes atendidos con el LLM
