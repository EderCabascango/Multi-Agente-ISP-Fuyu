"""Lógica del calendario, independiente de HTTP: la usan las rutas y, en la Fase 4, el agente."""

from collections import defaultdict
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from fuyu.agentes.ventas.calendario.reuniones import GeneradorLinks
from fuyu.nucleo.config import get_settings
from fuyu.agentes.ventas.modelos import Bloqueo, Cita, HorarioBase, Lead
from fuyu.nucleo.tiempo import UTC, a_local, zona

SQLSTATE_EXCLUSION = "23P01"


class ErrorCalendario(Exception):
    pass


class ConflictoHorario(ErrorCalendario):
    """Choca con otra cita activa (HTTP 409)."""


class HorarioNoDisponible(ErrorCalendario):
    """Fuera del horario base, dentro de un bloqueo o sin la anticipación mínima (HTTP 422)."""


class NoEncontrado(ErrorCalendario):
    """HTTP 404."""


def _duracion(minutos: int | None = None) -> timedelta:
    return timedelta(minutes=minutos or get_settings().duracion_cita_min)


def _minimo_permitido(ahora: datetime) -> datetime:
    return ahora + timedelta(hours=get_settings().anticipacion_min_horas)


def _solapa(a_ini: datetime, a_fin: datetime, b_ini: datetime, b_fin: datetime) -> bool:
    # Intervalos semiabiertos [inicio, fin): una cita que termina 10:00 no choca con otra que empieza 10:00.
    return a_ini < b_fin and b_ini < a_fin


def _citas_activas_en(
    db: Session, tenant_id: int, desde: datetime, hasta: datetime, excluir_id: int | None = None
):
    q = select(Cita).where(
        Cita.tenant_id == tenant_id, Cita.estado != "cancelada", Cita.inicio < hasta, Cita.fin > desde
    )
    if excluir_id is not None:
        q = q.where(Cita.id != excluir_id)
    return db.scalars(q).all()


def _bloqueos_en(db: Session, tenant_id: int, desde: datetime, hasta: datetime):
    return db.scalars(
        select(Bloqueo).where(Bloqueo.tenant_id == tenant_id, Bloqueo.inicio < hasta, Bloqueo.fin > desde)
    ).all()


# ---------- Disponibilidad ----------

def calcular_huecos(
    db: Session,
    tenant_id: int,
    desde: datetime,
    hasta: datetime,
    ahora: datetime,
    duracion_min: int | None = None,
) -> list[tuple[datetime, datetime]]:
    """Huecos libres en [desde, hasta): horarios base − bloqueos − citas activas − anticipación mínima.

    Los huecos se generan en bloques consecutivos de la duración de la cita desde el inicio
    de cada franja del horario base (09:00, 09:30, 10:00...). Todo se devuelve en UTC.
    """
    dur = _duracion(duracion_min)
    inicio_efectivo = max(desde, _minimo_permitido(ahora))
    if inicio_efectivo >= hasta:
        return []

    por_dia: dict[int, list[HorarioBase]] = defaultdict(list)
    for h in db.scalars(select(HorarioBase).where(HorarioBase.tenant_id == tenant_id)).all():
        por_dia[h.dia_semana].append(h)

    ocupados = [(b.inicio, b.fin) for b in _bloqueos_en(db, tenant_id, desde, hasta)]
    ocupados += [(c.inicio, c.fin) for c in _citas_activas_en(db, tenant_id, desde, hasta)]

    tz = zona()
    huecos: set[tuple[datetime, datetime]] = set()
    dia = a_local(desde).date()
    ultimo = a_local(hasta).date()
    while dia <= ultimo:
        for franja in por_dia[dia.weekday()]:
            t = datetime.combine(dia, franja.hora_inicio, tzinfo=tz)
            limite = datetime.combine(dia, franja.hora_fin, tzinfo=tz)
            while t + dur <= limite:
                ini, fin = t.astimezone(UTC), (t + dur).astimezone(UTC)
                if (
                    ini >= inicio_efectivo
                    and fin <= hasta
                    and not any(_solapa(ini, fin, o_ini, o_fin) for o_ini, o_fin in ocupados)
                ):
                    huecos.add((ini, fin))
                t += dur
        dia += timedelta(days=1)
    return sorted(huecos)


def _validar_horario(db: Session, tenant_id: int, inicio: datetime, fin: datetime, ahora: datetime) -> None:
    if inicio < _minimo_permitido(ahora):
        horas = get_settings().anticipacion_min_horas
        raise HorarioNoDisponible(f"La cita debe agendarse con al menos {horas:g} h de anticipación")

    ini_l, fin_l = a_local(inicio), a_local(fin)
    franjas = db.scalars(select(HorarioBase).where(
        HorarioBase.tenant_id == tenant_id, HorarioBase.dia_semana == ini_l.weekday()
    )).all()
    dentro = ini_l.date() == fin_l.date() and any(
        f.hora_inicio <= ini_l.time() and fin_l.time() <= f.hora_fin for f in franjas
    )
    if not dentro:
        raise HorarioNoDisponible("El horario está fuera de la disponibilidad semanal")
    if _bloqueos_en(db, tenant_id, inicio, fin):
        raise HorarioNoDisponible("El horario cae en un bloqueo")


def _validar_sin_choque(
    db: Session, tenant_id: int, inicio: datetime, fin: datetime, excluir_id: int | None = None
) -> None:
    if _citas_activas_en(db, tenant_id, inicio, fin, excluir_id):
        raise ConflictoHorario("Ya existe una cita en ese horario")


def _commit(db: Session) -> None:
    """Commit que traduce la violación de la restricción de exclusión a ConflictoHorario.

    Es la garantía real contra peticiones simultáneas: las validaciones previas son solo
    para dar mensajes claros.
    """
    try:
        db.commit()
    except IntegrityError as e:
        db.rollback()
        if getattr(e.orig, "sqlstate", None) == SQLSTATE_EXCLUSION:
            raise ConflictoHorario("Ya existe una cita en ese horario") from e
        raise


# ---------- Citas ----------

def obtener_cita(db: Session, tenant_id: int, cita_id: int) -> Cita:
    cita = db.scalar(
        select(Cita).options(selectinload(Cita.lead)).where(Cita.id == cita_id, Cita.tenant_id == tenant_id)
    )
    if cita is None:
        raise NoEncontrado(f"No existe la cita {cita_id}")
    return cita


def listar_citas(
    db: Session,
    tenant_id: int,
    desde: datetime | None = None,
    hasta: datetime | None = None,
    estado: str | None = None,
) -> list[Cita]:
    q = select(Cita).options(selectinload(Cita.lead)).where(Cita.tenant_id == tenant_id).order_by(Cita.inicio)
    if desde is not None:
        q = q.where(Cita.fin > desde)
    if hasta is not None:
        q = q.where(Cita.inicio < hasta)
    if estado is not None:
        q = q.where(Cita.estado == estado)
    return list(db.scalars(q).all())


def _asignar_modalidad(cita: Cita, lead: Lead, generador: GeneradorLinks) -> None:
    if cita.modalidad == "virtual":
        if not cita.link_reunion:
            cita.link_reunion = generador.generar()
    elif not cita.lugar:
        cita.lugar = lead.ciudad


# Dos puertas de entrada:
#   crear_cita / actualizar_cita              -> para el agente: SIEMPRE validan horario, bloqueos y anticipación.
#   crear_cita_admin / actualizar_cita_admin  -> solo para la API de admin: aceptan `forzar`.
# El agente nunca debe importar las variantes _admin (lo verifica tests/test_forzar_solo_admin.py).


def crear_cita(
    db: Session,
    *,
    tenant_id: int,
    lead_id: int,
    inicio: datetime,
    ahora: datetime,
    generador: GeneradorLinks,
    modalidad: str = "virtual",
    lugar: str | None = None,
    notas: str | None = None,
) -> Cita:
    return _crear_cita(
        db, tenant_id=tenant_id, lead_id=lead_id, inicio=inicio, ahora=ahora, generador=generador,
        modalidad=modalidad, lugar=lugar, notas=notas, duracion_min=None, validar_horario=True,
    )


def crear_cita_admin(
    db: Session,
    *,
    tenant_id: int,
    lead_id: int,
    inicio: datetime,
    ahora: datetime,
    generador: GeneradorLinks,
    modalidad: str = "virtual",
    lugar: str | None = None,
    notas: str | None = None,
    duracion_min: int | None = None,
    forzar: bool = False,
) -> Cita:
    return _crear_cita(
        db, tenant_id=tenant_id, lead_id=lead_id, inicio=inicio, ahora=ahora, generador=generador,
        modalidad=modalidad, lugar=lugar, notas=notas, duracion_min=duracion_min, validar_horario=not forzar,
    )


def actualizar_cita(
    db: Session,
    tenant_id: int,
    cita_id: int,
    *,
    ahora: datetime,
    generador: GeneradorLinks,
    inicio: datetime | None = None,
    estado: str | None = None,
    modalidad: str | None = None,
    lugar: str | None = None,
    notas: str | None = None,
) -> Cita:
    return _actualizar_cita(
        db, tenant_id, cita_id, ahora=ahora, generador=generador, inicio=inicio, estado=estado,
        modalidad=modalidad, lugar=lugar, notas=notas, validar_horario=True,
    )


def actualizar_cita_admin(
    db: Session,
    tenant_id: int,
    cita_id: int,
    *,
    ahora: datetime,
    generador: GeneradorLinks,
    inicio: datetime | None = None,
    estado: str | None = None,
    modalidad: str | None = None,
    lugar: str | None = None,
    notas: str | None = None,
    forzar: bool = False,
) -> Cita:
    return _actualizar_cita(
        db, tenant_id, cita_id, ahora=ahora, generador=generador, inicio=inicio, estado=estado,
        modalidad=modalidad, lugar=lugar, notas=notas, validar_horario=not forzar,
    )


def _crear_cita(
    db: Session,
    *,
    tenant_id: int,
    lead_id: int,
    inicio: datetime,
    ahora: datetime,
    generador: GeneradorLinks,
    modalidad: str = "virtual",
    lugar: str | None = None,
    notas: str | None = None,
    duracion_min: int | None,
    validar_horario: bool,
) -> Cita:
    lead = db.scalar(select(Lead).where(Lead.id == lead_id, Lead.tenant_id == tenant_id))
    if lead is None:
        raise NoEncontrado(f"No existe el lead {lead_id}")

    fin = inicio + _duracion(duracion_min)
    _validar_sin_choque(db, tenant_id, inicio, fin)
    if validar_horario:
        _validar_horario(db, tenant_id, inicio, fin, ahora)

    cita = Cita(tenant_id=tenant_id, lead=lead, inicio=inicio, fin=fin, modalidad=modalidad, lugar=lugar, notas=notas)
    _asignar_modalidad(cita, lead, generador)
    if lead.etapa in ("nuevo", "calificado"):
        lead.etapa = "cita_agendada"
    db.add(cita)
    _commit(db)
    return obtener_cita(db, tenant_id, cita.id)


def _actualizar_cita(
    db: Session,
    tenant_id: int,
    cita_id: int,
    *,
    ahora: datetime,
    generador: GeneradorLinks,
    inicio: datetime | None,
    estado: str | None,
    modalidad: str | None,
    lugar: str | None,
    notas: str | None,
    validar_horario: bool,
) -> Cita:
    """Reprogramar (nuevo inicio, misma duración), cancelar o cambiar estado/modalidad/lugar/notas."""
    cita = obtener_cita(db, tenant_id, cita_id)
    estado_anterior = cita.estado
    estado_final = estado or cita.estado

    reprograma = inicio is not None and inicio != cita.inicio
    reactiva = estado_anterior == "cancelada" and estado_final != "cancelada"

    if reprograma:
        duracion = cita.fin - cita.inicio
        nuevo_inicio, nuevo_fin = inicio, inicio + duracion
    else:
        nuevo_inicio, nuevo_fin = cita.inicio, cita.fin

    if estado_final != "cancelada" and (reprograma or reactiva):
        _validar_sin_choque(db, tenant_id, nuevo_inicio, nuevo_fin, excluir_id=cita.id)
        if validar_horario:
            _validar_horario(db, tenant_id, nuevo_inicio, nuevo_fin, ahora)

    if reprograma:
        cita.inicio, cita.fin = nuevo_inicio, nuevo_fin
        # Los recordatorios deben volver a enviarse para la nueva fecha.
        cita.recordatorio_24h_enviado = False
        cita.link_enviado = False
    if modalidad is not None:
        cita.modalidad = modalidad
    if lugar is not None:
        cita.lugar = lugar
    if notas is not None:
        cita.notas = notas
    cita.estado = estado_final
    _asignar_modalidad(cita, cita.lead, generador)

    lead = cita.lead
    if estado_final == "cancelada" and lead.etapa == "cita_agendada":
        otra_futura = db.scalar(
            select(Cita.id).where(
                Cita.lead_id == lead.id, Cita.id != cita.id, Cita.estado != "cancelada", Cita.fin > ahora
            )
        )
        if otra_futura is None:
            lead.etapa = "calificado"
    elif reactiva and lead.etapa in ("nuevo", "calificado"):
        lead.etapa = "cita_agendada"

    _commit(db)
    return obtener_cita(db, tenant_id, cita.id)
