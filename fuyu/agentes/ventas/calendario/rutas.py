from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from fuyu.agentes.ventas.calendario import servicio
from fuyu.agentes.ventas.calendario.ics import generar_ics
from fuyu.agentes.ventas.calendario.reuniones import GeneradorLinks, get_generador
from fuyu.nucleo.db import get_db
from fuyu.agentes.ventas.modelos import Bloqueo, HorarioBase
from fuyu.agentes.ventas.schemas import (
    BloqueoIn,
    BloqueoOut,
    BloqueoUpdate,
    CitaIn,
    CitaOut,
    CitaUpdate,
    EstadoCita,
    HorarioBaseIn,
    HorarioBaseOut,
    HorarioBaseUpdate,
    Hueco,
)
from fuyu.nucleo.seguridad import requiere_admin, requiere_token_ics
from fuyu.nucleo.tiempo import obtener_ahora, parsear_momento

RANGO_MAX = timedelta(days=62)

admin = APIRouter(dependencies=[Depends(requiere_admin)])
publico = APIRouter()


def _rango(desde: str | None, hasta: str | None, ahora: datetime, por_defecto: timedelta) -> tuple[datetime, datetime]:
    try:
        d = parsear_momento(desde) if desde else ahora
        h = parsear_momento(hasta, fin_de_dia=True) if hasta else d + por_defecto
    except ValueError as e:
        raise HTTPException(422, f"Fecha inválida: {e}") from e
    if h <= d:
        raise HTTPException(422, "'hasta' debe ser posterior a 'desde'")
    if h - d > RANGO_MAX:
        raise HTTPException(422, "El rango máximo es de 62 días")
    return d, h


# ---------- Disponibilidad y citas ----------

@admin.get("/disponibilidad", response_model=list[Hueco], tags=["calendario"])
def disponibilidad(
    desde: str | None = Query(None, description="YYYY-MM-DD o ISO 8601. Por defecto: ahora"),
    hasta: str | None = Query(None, description="YYYY-MM-DD (inclusive) o ISO 8601. Por defecto: desde + 7 días"),
    duracion_min: int | None = Query(None, ge=5, le=480),
    db: Session = Depends(get_db),
    ahora: datetime = Depends(obtener_ahora),
):
    d, h = _rango(desde, hasta, ahora, timedelta(days=7))
    return [Hueco(inicio=i, fin=f) for i, f in servicio.calcular_huecos(db, d, h, ahora, duracion_min)]


@admin.get("/citas", response_model=list[CitaOut], tags=["calendario"])
def listar_citas(
    desde: str | None = None,
    hasta: str | None = None,
    estado: EstadoCita | None = None,
    db: Session = Depends(get_db),
    ahora: datetime = Depends(obtener_ahora),
):
    d, h = _rango(desde, hasta, ahora, timedelta(days=30))
    return servicio.listar_citas(db, d, h, estado)


@admin.get("/citas/{cita_id}", response_model=CitaOut, tags=["calendario"])
def ver_cita(cita_id: int, db: Session = Depends(get_db)):
    return servicio.obtener_cita(db, cita_id)


@admin.post("/citas", response_model=CitaOut, status_code=status.HTTP_201_CREATED, tags=["calendario"])
def crear_cita(
    datos: CitaIn,
    db: Session = Depends(get_db),
    ahora: datetime = Depends(obtener_ahora),
    generador: GeneradorLinks = Depends(get_generador),
):
    return servicio.crear_cita_admin(
        db,
        lead_id=datos.lead_id,
        inicio=datos.inicio,
        ahora=ahora,
        generador=generador,
        modalidad=datos.modalidad,
        lugar=datos.lugar,
        notas=datos.notas,
        duracion_min=datos.duracion_min,
        forzar=datos.forzar,
    )


@admin.patch("/citas/{cita_id}", response_model=CitaOut, tags=["calendario"])
def actualizar_cita(
    cita_id: int,
    datos: CitaUpdate,
    db: Session = Depends(get_db),
    ahora: datetime = Depends(obtener_ahora),
    generador: GeneradorLinks = Depends(get_generador),
):
    return servicio.actualizar_cita_admin(
        db,
        cita_id,
        ahora=ahora,
        generador=generador,
        inicio=datos.inicio,
        estado=datos.estado,
        modalidad=datos.modalidad,
        lugar=datos.lugar,
        notas=datos.notas,
        forzar=datos.forzar,
    )


# ---------- Horarios base ----------

@admin.get("/horarios-base", response_model=list[HorarioBaseOut], tags=["horarios"])
def listar_horarios(db: Session = Depends(get_db)):
    return db.scalars(select(HorarioBase).order_by(HorarioBase.dia_semana, HorarioBase.hora_inicio)).all()


@admin.post("/horarios-base", response_model=HorarioBaseOut, status_code=201, tags=["horarios"])
def crear_horario(datos: HorarioBaseIn, db: Session = Depends(get_db)):
    h = HorarioBase(**datos.model_dump())
    db.add(h)
    db.commit()
    return h


@admin.patch("/horarios-base/{horario_id}", response_model=HorarioBaseOut, tags=["horarios"])
def actualizar_horario(horario_id: int, datos: HorarioBaseUpdate, db: Session = Depends(get_db)):
    h = db.get(HorarioBase, horario_id)
    if h is None:
        raise HTTPException(404, "Horario no encontrado")
    for campo, valor in datos.model_dump(exclude_unset=True).items():
        setattr(h, campo, valor)
    if h.hora_fin <= h.hora_inicio:
        raise HTTPException(422, "hora_fin debe ser posterior a hora_inicio")
    db.commit()
    return h


@admin.delete("/horarios-base/{horario_id}", status_code=204, tags=["horarios"])
def borrar_horario(horario_id: int, db: Session = Depends(get_db)):
    h = db.get(HorarioBase, horario_id)
    if h is None:
        raise HTTPException(404, "Horario no encontrado")
    db.delete(h)
    db.commit()


# ---------- Bloqueos ----------

@admin.get("/bloqueos", response_model=list[BloqueoOut], tags=["bloqueos"])
def listar_bloqueos(
    desde: str | None = None,
    hasta: str | None = None,
    db: Session = Depends(get_db),
    ahora: datetime = Depends(obtener_ahora),
):
    d, h = _rango(desde, hasta, ahora, timedelta(days=60))
    q = select(Bloqueo).where(Bloqueo.inicio < h, Bloqueo.fin > d).order_by(Bloqueo.inicio)
    return db.scalars(q).all()


@admin.post("/bloqueos", response_model=BloqueoOut, status_code=201, tags=["bloqueos"])
def crear_bloqueo(datos: BloqueoIn, db: Session = Depends(get_db)):
    b = Bloqueo(**datos.model_dump())
    db.add(b)
    db.commit()
    return b


@admin.patch("/bloqueos/{bloqueo_id}", response_model=BloqueoOut, tags=["bloqueos"])
def actualizar_bloqueo(bloqueo_id: int, datos: BloqueoUpdate, db: Session = Depends(get_db)):
    b = db.get(Bloqueo, bloqueo_id)
    if b is None:
        raise HTTPException(404, "Bloqueo no encontrado")
    for campo, valor in datos.model_dump(exclude_unset=True).items():
        setattr(b, campo, valor)
    if b.fin <= b.inicio:
        raise HTTPException(422, "fin debe ser posterior a inicio")
    db.commit()
    return b


@admin.delete("/bloqueos/{bloqueo_id}", status_code=204, tags=["bloqueos"])
def borrar_bloqueo(bloqueo_id: int, db: Session = Depends(get_db)):
    b = db.get(Bloqueo, bloqueo_id)
    if b is None:
        raise HTTPException(404, "Bloqueo no encontrado")
    db.delete(b)
    db.commit()


# ---------- Feed iCal ----------

@publico.get("/calendario.ics", dependencies=[Depends(requiere_token_ics)], tags=["calendario"])
def calendario_ics(db: Session = Depends(get_db), ahora: datetime = Depends(obtener_ahora)):
    citas = [c for c in servicio.listar_citas(db, desde=ahora - timedelta(days=60)) if c.estado != "cancelada"]
    return Response(
        generar_ics(citas, ahora),
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": 'inline; filename="fuyu.ics"', "Cache-Control": "no-cache"},
    )
