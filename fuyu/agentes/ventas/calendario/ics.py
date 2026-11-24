"""Feed iCal (RFC 5545) de solo lectura para suscribirse desde el celular."""

from collections.abc import Iterable
from datetime import datetime

from fuyu.nucleo.config import get_settings
from fuyu.agentes.ventas.modelos import Cita
from fuyu.nucleo.tiempo import UTC

_ESTADO_ICS = {"pendiente": "TENTATIVE", "confirmada": "CONFIRMED"}


def _fecha(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _escapar(texto: str) -> str:
    return (
        texto.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
        .replace("\r\n", "\\n").replace("\n", "\\n")
    )


def _plegar(linea: str) -> list[str]:
    """Corta líneas de más de 75 octetos sin partir caracteres UTF-8."""
    partes, actual, largo = [], "", 0
    for ch in linea:
        n = len(ch.encode("utf-8"))
        limite = 75 if not partes else 74  # las continuaciones empiezan con un espacio
        if largo + n > limite:
            partes.append(actual)
            actual, largo = "", 0
        actual += ch
        largo += n
    partes.append(actual)
    return [partes[0]] + [" " + p for p in partes[1:]]


def generar_ics(citas: Iterable[Cita], ahora: datetime, nombre_calendario: str = "Fuyu · Citas") -> str:
    lineas = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Fuyu//Agentes ERP//ES",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_escapar(nombre_calendario)}",
        f"X-WR-TIMEZONE:{get_settings().tz_negocio}",
        "REFRESH-INTERVAL;VALUE=DURATION:PT15M",
        "X-PUBLISHED-TTL:PT15M",
    ]
    for c in citas:
        lead = c.lead
        quien = lead.nombre or lead.telefono
        titulo = quien + (f" ({lead.ciudad})" if lead.ciudad else "")
        if c.modalidad == "presencial":
            titulo += " · presencial"
        detalle = [
            f"Teléfono: {lead.telefono}",
            f"Ciudad: {lead.ciudad or '-'}",
            f"Rubro: {lead.rubro or '-'}",
            f"Problema: {lead.problema or '-'}",
            f"Estado: {c.estado}",
        ]
        if c.link_reunion:
            detalle.append(f"Link: {c.link_reunion}")
        if c.notas:
            detalle.append(f"Notas: {c.notas}")

        evento = [
            "BEGIN:VEVENT",
            f"UID:cita-{c.id}@fuyu",
            f"DTSTAMP:{_fecha(ahora)}",
            f"DTSTART:{_fecha(c.inicio)}",
            f"DTEND:{_fecha(c.fin)}",
            f"SUMMARY:{_escapar(titulo)}",
            f"DESCRIPTION:{_escapar(chr(10).join(detalle))}",
            f"STATUS:{_ESTADO_ICS.get(c.estado, 'CONFIRMED')}",
        ]
        lugar = c.lugar if c.modalidad == "presencial" else c.link_reunion
        if lugar:
            evento.append(f"LOCATION:{_escapar(lugar)}")
        if c.link_reunion:
            evento.append(f"URL:{c.link_reunion}")
        evento.append("END:VEVENT")
        lineas += evento
    lineas.append("END:VCALENDAR")

    salida: list[str] = []
    for linea in lineas:
        salida += _plegar(linea)
    return "\r\n".join(salida) + "\r\n"
