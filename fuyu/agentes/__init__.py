"""Catálogo de módulos de agentes. Cada ISP habilita los que contrate (AGENTES_HABILITADOS)."""

from importlib import import_module

from fuyu.agentes.modulo import ModuloAgente

# nombre -> paquete que expone `modulo`. Los agentes sin implementar no se listan todavía.
IMPLEMENTADOS = {
    "ventas": "fuyu.agentes.ventas",
    "pagos": "fuyu.agentes.pagos",
    "soporte": "fuyu.agentes.soporte",
    "asistente": "fuyu.agentes.asistente",
}


def cargar(nombres: list[str]) -> list[ModuloAgente]:
    desconocidos = [n for n in nombres if n not in IMPLEMENTADOS]
    if desconocidos:
        raise ValueError(
            f"Agentes desconocidos en AGENTES_HABILITADOS: {', '.join(desconocidos)}. "
            f"Disponibles: {', '.join(IMPLEMENTADOS)}"
        )
    return [import_module(IMPLEMENTADOS[n]).modulo for n in nombres]
