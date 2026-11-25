"""Grafo LangGraph de un mensaje: reglas → clasificar → agente | traspaso | saludo."""

import logging
from dataclasses import dataclass
from datetime import datetime
from importlib import import_module
from typing import Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy.orm import Session

from fuyu.agentes.pagos import servicio as pagos
from fuyu.erp.cliente import FabricaErp
from fuyu.gateway import Contexto, ToolGateway
from fuyu.nucleo.config import Settings
from fuyu.nucleo.modelos import Contacto, Tenant
from fuyu.orquestador import intencion
from fuyu.orquestador.agente_llm import ejecutar_agente
from fuyu.orquestador.intencion import Clasificacion
from fuyu.orquestador.llm import ModeloLLM
from fuyu.orquestador.prompts_base import REGLAS_COMUNES

log = logging.getLogger(__name__)

# Agentes con instrucciones propias (el asistente interno A1 no atiende por WhatsApp).
AGENTES_WHATSAPP = ("pagos", "soporte", "ventas")


class Estado(TypedDict, total=False):
    texto: str
    historial: list[dict[str, Any]]
    clasificacion: Clasificacion
    agente: str | None
    respuesta: str | None
    traspaso: str | None
    enojo: bool


@dataclass
class Dependencias:
    db: Session
    tenant: Tenant
    contacto: Contacto
    llm: ModeloLLM
    fabrica_erp: FabricaErp
    settings: Settings
    conversacion: str
    ahora: datetime


def _prompt_agente(nombre: str) -> str:
    return import_module(f"fuyu.agentes.{nombre}.prompt").PROMPT


def saludo(tenant: Tenant) -> str:
    opciones = []
    if "soporte" in tenant.agentes:
        opciones.append("problemas con su internet")
    if "pagos" in tenant.agentes:
        opciones.append("su deuda y reportar pagos")
    if "ventas" in tenant.agentes:
        opciones.append("planes y nuevas instalaciones")
    ayuda = f" Puedo ayudarle con {_unir(opciones)}." if opciones else ""
    return f"¡Hola! Soy el asistente virtual de {tenant.nombre}.{ayuda} ¿En qué le puedo ayudar? 😊"


def _unir(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " y " + items[-1]


def construir_grafo(d: Dependencias):
    """Un grafo por mensaje: los nodos cierran sobre la sesión, el tenant y el contacto de ese mensaje."""

    def reglas(e: Estado) -> Estado:
        motivo = intencion.reglas_de_traspaso(e["texto"])
        return {"traspaso": motivo} if motivo else {}

    def clasificar(e: Estado) -> Estado:
        c = intencion.clasificar(d.llm, isp=d.tenant.nombre, historial=e["historial"], texto=e["texto"],
                                 agente_activo=d.contacto.agente_activo)
        if c.intencion == "humano" or c.enojo or c.confianza < d.settings.llm_confianza_minima:
            if c.enojo:
                motivo = f"Cliente molesto: {c.motivo}".strip(": ")
            elif c.intencion == "humano":
                motivo = c.motivo or "Requiere atención humana"
            else:
                motivo = f"Baja confianza del clasificador ({c.confianza:.2f}): {c.motivo}"
            return {"clasificacion": c, "traspaso": motivo, "enojo": c.enojo}
        agente = intencion.AGENTE_DE.get(c.intencion)
        if agente is None and c.intencion == "otro":
            agente = d.contacto.agente_activo  # "gracias", "ok": sigue el tema que llevaba
        if agente is not None and (agente not in d.tenant.agentes or agente not in AGENTES_WHATSAPP):
            return {"clasificacion": c, "traspaso": f"El cliente pide «{c.intencion}» y el ISP no tiene ese módulo"}
        return {"clasificacion": c, "agente": agente}

    def agente(e: Estado) -> Estado:
        nombre = e["agente"]
        gw = ToolGateway(
            d.db, Contexto(tenant=d.tenant, agente=nombre, conversacion=d.conversacion, contacto=d.contacto,
                           embeber=d.llm.embeber),
            fabrica_erp=d.fabrica_erp)
        sistema = REGLAS_COMUNES.format(isp=d.tenant.nombre) + "\n" + _prompt_agente(nombre) + "\n\n" + _identidad(gw)
        if nombre == "pagos":
            sistema += _comprobante_pendiente(d, gw)
        r = ejecutar_agente(d.llm, gw, sistema=sistema, historial=[*e["historial"], {"role": "user", "content": e["texto"]}],
                            max_pasos=d.settings.llm_max_pasos)
        d.contacto.agente_activo = nombre
        return {"respuesta": r.texto, "traspaso": r.traspaso}

    def _saludo(e: Estado) -> Estado:
        return {"respuesta": saludo(d.tenant)}

    def entrada(e: Estado) -> str:
        return "agente" if e.get("agente") else "reglas"  # una imagen de comprobante entra directo al agente de pagos

    def despues_de_reglas(e: Estado) -> str:
        return "traspaso" if e.get("traspaso") else "clasificar"

    def despues_de_clasificar(e: Estado) -> str:
        if e.get("traspaso"):
            return "traspaso"
        return "agente" if e.get("agente") else "saludo"

    def traspaso(e: Estado) -> Estado:
        return {}  # el efecto (modo=humano, aviso) lo aplica el orquestador al leer el estado final

    g = StateGraph(Estado)
    g.add_node("reglas", reglas)
    g.add_node("clasificar", clasificar)
    g.add_node("agente", agente)
    g.add_node("saludo", _saludo)
    g.add_node("traspaso", traspaso)
    g.add_conditional_edges(START, entrada, ["reglas", "agente"])
    g.add_conditional_edges("reglas", despues_de_reglas, ["traspaso", "clasificar"])
    g.add_conditional_edges("clasificar", despues_de_clasificar, ["traspaso", "agente", "saludo"])
    g.add_conditional_edges("agente", lambda e: "traspaso" if e.get("traspaso") else END, ["traspaso", END])
    g.add_edge("saludo", END)
    g.add_edge("traspaso", END)
    return g.compile()


def _identidad(gw: ToolGateway) -> str:
    """Identifica al cliente por su teléfono antes de que el modelo actúe; así la identidad no depende de él."""
    if not any(h.nombre == "identificar_cliente" for h in gw.herramientas()):
        return "Esta conversación no requiere identificar al cliente en el ERP."
    r = gw.ejecutar("identificar_cliente")
    if r.ok and r.datos.get("identificado"):
        return (f"Cliente identificado por su número: {r.datos['nombre']} (código {r.datos['codigo']}, "
                f"servicio {r.datos['estado']}). Ya puedes usar sus herramientas.")
    if r.ok:
        return ("El número NO corresponde a un cliente registrado (o hay varios con él). No puedes consultar cuentas "
                "ni registrar pagos o tickets: pide que lo atienda una persona con pasar_a_humano.")
    return "No se pudo consultar el ERP ahora. No inventes datos: discúlpate y usa pasar_a_humano."


def _comprobante_pendiente(d: Dependencias, gw: ToolGateway) -> str:
    """Si el cliente tiene un comprobante leído esperando su confirmación, el agente lo ve y puede registrarlo."""
    c = pagos.pendiente(d.db, d.tenant.id, d.contacto.id, d.ahora)
    if c is None:
        return ""
    if c.estado == "pendiente_confirmacion":
        gw.contexto.pago_pendiente = c.pago
        gw.contexto.al_registrar = lambda pago_id: pagos.marcar_registrado(d.db, c, pago_id)
    return "\n\n" + pagos.nota_para_el_agente(c)
