"""Fechas: en la base todo es UTC; al cliente y a ti se muestra en hora local del negocio."""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from fuyu.nucleo.config import get_settings

UTC = timezone.utc

DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MESES = [
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
]


def zona() -> ZoneInfo:
    return ZoneInfo(get_settings().tz_negocio)


def ahora_utc() -> datetime:
    return datetime.now(UTC)


def obtener_ahora() -> datetime:
    """Dependencia de FastAPI; los tests la reemplazan por un reloj fijo."""
    return ahora_utc()


def a_utc(dt: datetime) -> datetime:
    """Una fecha sin zona se interpreta como hora local del negocio."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=zona())
    return dt.astimezone(UTC)


def a_local(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(zona())


def local(anio: int, mes: int, dia: int, hora: int = 0, minuto: int = 0) -> datetime:
    """Atajo: fecha/hora local del negocio, devuelta en UTC."""
    return datetime(anio, mes, dia, hora, minuto, tzinfo=zona()).astimezone(UTC)


def fecha_humana(dt: datetime) -> str:
    """'viernes 13 de noviembre, 10:00'"""
    l = a_local(dt)
    return f"{DIAS[l.weekday()]} {l.day} de {MESES[l.month - 1]}, {l:%H:%M}"


def parsear_momento(valor: str, fin_de_dia: bool = False) -> datetime:
    """Acepta 'YYYY-MM-DD' (día local) o un ISO 8601 con o sin zona. Devuelve UTC.

    Con fin_de_dia=True una fecha sola se toma como el final de ese día (inclusive).
    """
    valor = valor.strip()
    if len(valor) == 10:
        d = date.fromisoformat(valor)
        dt = datetime.combine(d, time(0), tzinfo=zona())
        if fin_de_dia:
            dt += timedelta(days=1)
        return dt.astimezone(UTC)
    # En una query string sin codificar, el '+' de la zona llega como espacio.
    if "T" in valor and " " in valor:
        valor = valor.replace(" ", "+")
    return a_utc(datetime.fromisoformat(valor.replace("Z", "+00:00")))
