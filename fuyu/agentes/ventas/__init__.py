"""A3 · Agente de ventas: prospectos, calificación, agenda de reuniones/instalaciones.

Hoy opera el tenant Fuyu (agenda de reuniones comerciales). Para ISPs se extenderá con
planes, cobertura y órdenes de instalación (fase P9).
"""

from fuyu.agentes.modulo import ModuloAgente
from fuyu.agentes.ventas import leads
from fuyu.agentes.ventas.calendario import rutas as calendario
from fuyu.agentes.ventas.calendario.servicio import ConflictoHorario, HorarioNoDisponible, NoEncontrado

modulo = ModuloAgente(
    nombre="ventas",
    descripcion="Prospectos, calificación y agenda",
    routers=[calendario.admin, calendario.publico, leads.router],
    errores_http={ConflictoHorario: 409, HorarioNoDisponible: 422, NoEncontrado: 404},
)
