"""Modelos Pydantic de entrada y salida.

Entradas: una fecha sin zona se interpreta como hora local del negocio y se pasa a UTC.
Salidas: todas las fechas se devuelven en hora local (ISO 8601 con -05:00).
"""

from datetime import datetime, time
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, PlainSerializer, computed_field, model_validator

from fuyu.nucleo.telefonos import normalizar_telefono
from fuyu.nucleo.tiempo import DIAS, a_local, a_utc, fecha_humana

FechaEntrada = Annotated[datetime, AfterValidator(a_utc)]
FechaLocal = Annotated[datetime, PlainSerializer(lambda d: a_local(d).isoformat(), return_type=str)]

Etapa = Literal["nuevo", "calificado", "cita_agendada", "cliente", "descartado"]
Modo = Literal["bot", "humano"]
Modalidad = Literal["virtual", "presencial"]
EstadoCita = Literal["pendiente", "confirmada", "cancelada", "realizada", "no_asistio"]


class _ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------- Horarios base ----------

class HorarioBaseIn(BaseModel):
    dia_semana: int = Field(ge=0, le=6, description="0 = lunes ... 6 = domingo")
    hora_inicio: time
    hora_fin: time

    @model_validator(mode="after")
    def _rango(self):
        if self.hora_fin <= self.hora_inicio:
            raise ValueError("hora_fin debe ser posterior a hora_inicio")
        return self


class HorarioBaseUpdate(BaseModel):
    dia_semana: int | None = Field(default=None, ge=0, le=6)
    hora_inicio: time | None = None
    hora_fin: time | None = None


class HorarioBaseOut(_ORM):
    id: int
    dia_semana: int
    hora_inicio: time
    hora_fin: time

    @computed_field
    @property
    def dia_nombre(self) -> str:
        return DIAS[self.dia_semana]


# ---------- Bloqueos ----------

class BloqueoIn(BaseModel):
    inicio: FechaEntrada
    fin: FechaEntrada
    motivo: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _rango(self):
        if self.fin <= self.inicio:
            raise ValueError("fin debe ser posterior a inicio")
        return self


class BloqueoUpdate(BaseModel):
    inicio: FechaEntrada | None = None
    fin: FechaEntrada | None = None
    motivo: str | None = Field(default=None, max_length=200)


class BloqueoOut(_ORM):
    id: int
    inicio: FechaLocal
    fin: FechaLocal
    motivo: str | None


# ---------- Disponibilidad ----------

class Hueco(BaseModel):
    inicio: FechaLocal
    fin: FechaLocal

    @computed_field
    @property
    def etiqueta(self) -> str:
        return fecha_humana(self.inicio)


# ---------- Leads ----------

class LeadIn(BaseModel):
    telefono: Annotated[str, AfterValidator(normalizar_telefono)] = Field(
        description="Cualquier formato: 0982892471, +593 98 289 2471... Se guarda como 593982892471",
        max_length=30,
    )
    nombre: str | None = Field(default=None, max_length=120)
    ciudad: str | None = Field(default=None, max_length=120)
    rubro: str | None = Field(default=None, max_length=200)
    problema: str | None = None


class LeadResumen(_ORM):
    id: int
    telefono: str
    nombre: str | None
    ciudad: str | None
    rubro: str | None
    problema: str | None


class LeadOut(LeadResumen):
    etapa: Etapa
    modo: Modo
    creado: FechaLocal
    actualizado: FechaLocal


# ---------- Citas ----------

class CitaIn(BaseModel):
    lead_id: int
    inicio: FechaEntrada
    modalidad: Modalidad = "virtual"
    lugar: str | None = Field(default=None, max_length=200)
    notas: str | None = None
    duracion_min: int | None = Field(default=None, ge=5, le=480)
    forzar: bool = Field(
        default=False,
        description="Permite agendar fuera del horario base, en un bloqueo o sin la anticipación mínima. "
        "Nunca permite solapar con otra cita.",
    )


class CitaUpdate(BaseModel):
    inicio: FechaEntrada | None = Field(default=None, description="Reprogramar (conserva la duración)")
    estado: EstadoCita | None = None
    modalidad: Modalidad | None = None
    lugar: str | None = Field(default=None, max_length=200)
    notas: str | None = None
    forzar: bool = False


class CitaOut(_ORM):
    id: int
    lead_id: int
    inicio: FechaLocal
    fin: FechaLocal
    modalidad: Modalidad
    lugar: str | None
    link_reunion: str | None
    estado: EstadoCita
    notas: str | None
    recordatorio_24h_enviado: bool
    link_enviado: bool
    lead: LeadResumen

    @computed_field
    @property
    def etiqueta(self) -> str:
        return fecha_humana(self.inicio)
