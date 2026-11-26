"""Grafo LangGraph de un mensaje: reglas → clasificar → agente | traspaso | saludo."""

import logging
import re
from dataclasses import dataclass
from datetime import datetime
from importlib import import_module
from typing import Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy.orm import Session

from fuyu.agentes.pagos import servicio as pagos
from fuyu.canales.whatsapp.cliente import ClienteWhatsApp, FabricaClientes
from fuyu.erp.cliente import ErpNoConfigurado, FabricaErp
from fuyu.identidad import servicio as identidad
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
    silenciar: bool  # el traspaso calla al bot (lo pidió el cliente, enojo o tema legal)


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
    fabrica_whatsapp: FabricaClientes | None = None

    def whatsapp(self) -> ClienteWhatsApp | None:
        """El canal para el código de verificación; sin él, el nivel fuerte simplemente no está disponible."""
        if self.fabrica_whatsapp is None:
            return None
        try:
            return self.fabrica_whatsapp(self.tenant)
        except Exception:
            log.warning("No se pudo crear el cliente de WhatsApp del tenant %s", self.tenant.slug, exc_info=True)
            return None


# El modelo a veces afirma que ya mandó el código sin haber llamado a la herramienta: eso se comprueba aquí, no se confía.
_DICE_QUE_ENVIO = re.compile(r"\b(enviamos|hemos enviado|le (he )?envi[eé]|se (le )?envi[oó]|se (le )?ha enviado|fue enviado|"
                             r"acab\w+ de enviar\w*|cuando (lo )?reciba)", re.IGNORECASE)
SIN_CODIGO = ("Por ahora no pude enviar el código de verificación, así que no puedo darle saldos por este chat. "
              "¿Desea que le atienda una persona de nuestro equipo? 🙏")


def _codigo_real(gw: ToolGateway, texto: str | None) -> str | None:
    """Si la respuesta dice que se envió un código y no hay ninguno pendiente, se envía de verdad; si no se puede, se corrige."""
    if not texto or not re.search(r"c[oó]digo", texto, re.IGNORECASE) or not _DICE_QUE_ENVIO.search(texto):
        return texto
    v, ctx = gw.contexto.verificacion, gw.contexto
    if v is not None and v.codigo_expira is not None and v.codigo_expira > ctx.reloj():
        return texto
    log.warning("El modelo dijo haber enviado un código que no existía (conversación %s)", ctx.conversacion)
    return texto if gw.ejecutar("solicitar_codigo", {}).ok else SIN_CODIGO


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


# El modelo a veces promete que una persona escribirá sin haber avisado a nadie: si lo promete, se avisa.
_PROMETE_PERSONA = re.compile(r"\b(le voy a (comunicar|pasar|derivar)|le (comunico|paso|derivo) (ahora )?(mismo )?con|"
                              r"le escribir[aá]n?\b.{0,20}\bchat)", re.IGNORECASE)


def no_puedo(tenant: Tenant) -> str:
    return ("Eso no puedo hacerlo por este chat. " + saludo(tenant).split(". ", 1)[1].replace(" ¿En qué le puedo ayudar? 😊", "")
            + " Si prefiere, escriba «quiero hablar con una persona».")


def construir_grafo(d: Dependencias):
    """Un grafo por mensaje: los nodos cierran sobre la sesión, el tenant y el contacto de ese mensaje."""

    def reglas(e: Estado) -> Estado:
        motivo = intencion.reglas_de_traspaso(e["texto"])
        return {"traspaso": motivo, "silenciar": True} if motivo else {}

    def clasificar(e: Estado) -> Estado:
        c = intencion.clasificar(d.llm, isp=d.tenant.nombre, historial=e["historial"], texto=e["texto"],
                                 agente_activo=d.contacto.agente_activo)
        if c.pide_persona or c.enojo:
            motivo = (f"Cliente molesto: {c.motivo}".strip(": ") if c.enojo else c.motivo or "El cliente pide una persona")
            return {"clasificacion": c, "traspaso": motivo, "enojo": c.enojo, "silenciar": True}
        if c.intencion == "humano":  # algo fuera de lo que el bot hace, sin pedir una persona: se dice y se sigue atendiendo
            return {"clasificacion": c, "respuesta": no_puedo(d.tenant)}
        # Una duda del clasificador NO silencia el bot: con un tema reconocible lo atiende ese agente (que puede preguntar y
        # tiene sus permisos controlados por código); sin tema, se responde el saludo con lo que se puede hacer.
        dudoso = c.confianza < d.settings.llm_confianza_minima
        agente = intencion.AGENTE_DE.get(c.intencion)
        if agente is None and c.intencion == "otro":
            agente = d.contacto.agente_activo  # "gracias", "ok": sigue el tema que llevaba
        if agente is not None and (agente not in d.tenant.agentes or agente not in AGENTES_WHATSAPP):
            if dudoso:
                return {"clasificacion": c}
            return {"clasificacion": c, "traspaso": f"El cliente pide «{c.intencion}» y el ISP no tiene ese módulo"}
        return {"clasificacion": c, "agente": agente}

    def agente(e: Estado) -> Estado:
        nombre = e["agente"]
        gw = ToolGateway(
            d.db, Contexto(tenant=d.tenant, agente=nombre, conversacion=d.conversacion, contacto=d.contacto,
                           embeber=d.llm.embeber),
            fabrica_erp=d.fabrica_erp)
        sistema = REGLAS_COMUNES.format(isp=d.tenant.nombre) + "\n" + _prompt_agente(nombre) + "\n\n" + _identidad(d, gw)
        if nombre == "pagos":
            sistema += _comprobante_pendiente(d, gw)
        r = ejecutar_agente(d.llm, gw, sistema=sistema, historial=[*e["historial"], {"role": "user", "content": e["texto"]}],
                            max_pasos=d.settings.llm_max_pasos)
        d.contacto.agente_activo = nombre
        respuesta, motivo = _codigo_real(gw, r.texto), r.traspaso
        if motivo is None and respuesta and _PROMETE_PERSONA.search(respuesta):
            motivo = "El bot le dijo al cliente que una persona le escribiría"
        return {"respuesta": respuesta, "traspaso": motivo, "silenciar": r.lo_pidio}

    def _saludo(e: Estado) -> Estado:
        return {"respuesta": saludo(d.tenant)}

    def entrada(e: Estado) -> str:
        return "agente" if e.get("agente") else "reglas"  # una imagen de comprobante entra directo al agente de pagos

    def despues_de_reglas(e: Estado) -> str:
        return "traspaso" if e.get("traspaso") else "clasificar"

    def despues_de_clasificar(e: Estado) -> str:
        if e.get("traspaso"):
            return "traspaso"
        if e.get("respuesta"):
            return END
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
    g.add_conditional_edges("clasificar", despues_de_clasificar, ["traspaso", "agente", "saludo", END])
    g.add_conditional_edges("agente", lambda e: "traspaso" if e.get("traspaso") else END, ["traspaso", END])
    g.add_edge("saludo", END)
    g.add_edge("traspaso", END)
    return g.compile()


def _identidad(d: Dependencias, gw: ToolGateway) -> str:
    """Carga el nivel de verificación de quien escribe. El número de WhatsApp es el canal, no la identidad: solo permite tratar
    a quien escribe como POSIBLE titular (registrar un pago o un ticket); saldos y datos confidenciales piden cédula y código.
    Se hace antes de que el modelo actúe, para que no dependa de él."""
    ctx = gw.contexto
    ctx.ahora, ctx.whatsapp = d.ahora, d.whatsapp()
    if not any(h.nombre == "verificar_cedula" for h in gw.herramientas()):
        return "Esta conversación no requiere identificar al cliente en el ERP."
    v, nivel = identidad.vigente(d.db, d.tenant.id, d.contacto.id, d.ahora, d.settings)
    if v is None:  # ¿escribe desde el número registrado de un cliente?
        try:
            v = identidad.por_numero(d.db, d.tenant, d.contacto, d.fabrica_erp(d.tenant), ahora=d.ahora, s=d.settings)
        except ErpNoConfigurado:
            v = None
        nivel = identidad.NUMERO if v is not None else identidad.NINGUNO
    if v is not None:
        ctx.verificacion, ctx.cliente_id, ctx.nivel = v, v.cliente_id, nivel

    if nivel == identidad.NINGUNO:
        return ("Quien escribe NO está verificado, y puede ser el titular o cualquier otra persona (un familiar, un vecino). "
                "Antes de registrar un pago o un ticket, o de dar cualquier dato del servicio, pida SOLO la cédula del titular, en "
                "una frase corta (sin pedir nombre ni qué relación tiene), y use verificar_cedula. No diga si un cliente "
                "existe ni dé pistas. Si no puede verificar, no insista más de la cuenta y ofrezca una persona (pasar_a_humano).")
    quien = f"{v.relacion or 'persona'}{' ' + v.nombre_declarado if v.nombre_declarado else ''}"
    if nivel == identidad.NUMERO:
        return ("Quien escribe lo hace desde el número registrado de un cliente (posible titular), pero NO está verificado con "
                "cédula. Puede registrar pagos, abrir tickets y consultar el estado del servicio, SIN pedirle la cédula. No diga "
                "ni insinúe saldos, deudas, montos ni meses de mora, ni dé datos personales. Si los pide, explique que por "
                "seguridad hacen falta la cédula del titular (verificar_cedula) y un código que se enviará a su WhatsApp "
                "registrado (solicitar_codigo, confirmar_codigo). Si dice que el pago o el servicio es de OTRA persona, pídale la "
                "cédula de ese titular con verificar_cedula.")
    if nivel == identidad.BASICA:
        return (f"Cédula verificada: quien escribe ({quien}) dio la cédula del titular. Puede registrar pagos y tickets, pero "
                "NO puede ver ni oír saldos, deudas, montos ni meses de mora. Si los pide, ofrezca enviar el código al WhatsApp "
                "registrado del titular (solicitar_codigo) y que lo escriba (confirmar_codigo); mientras tanto solo diga que "
                "el pago queda en revisión.")
    return (f"Verificación FUERTE: quien escribe ({quien}) dio la cédula y confirmó el código del titular. Puede consultar y "
            "explicar el estado de cuenta (consultar_estado_cuenta) y el servicio.")


def _activar_comprobante(d: Dependencias, gw: ToolGateway, c) -> str:
    """Deja el comprobante listo para que el cliente lo confirme (validándolo si faltaba saber a nombre de quién era)."""
    ctx = gw.contexto
    if c.estado == "esperando_verificacion":
        try:
            r = pagos.completar_validacion(d.db, d.tenant, d.contacto, c, ctx.cliente_id, d.fabrica_erp(d.tenant), d.settings, d.ahora)
        except ErpNoConfigurado:
            return "No se pudo revisar el comprobante ahora: ofrezca una persona (pasar_a_humano)."
        if r.tipo == "respuesta":
            return f"Este comprobante no se puede registrar. Dígale al cliente: {r.texto}"
        if r.tipo == "traspaso":
            return f"Este comprobante requiere a una persona: use pasar_a_humano con el motivo «{r.motivo}»."
    if c.estado == "pendiente_confirmacion":
        ctx.pago_pendiente = c.pago
        ctx.al_registrar = lambda pago_id: pagos.marcar_registrado(d.db, c, pago_id)
    return pagos.nota_para_el_agente(c, ctx.nivel)


def _comprobante_pendiente(d: Dependencias, gw: ToolGateway) -> str:
    """Si el cliente tiene un comprobante esperando (su confirmación o saber de quién es), el agente lo ve y puede seguir."""
    c = pagos.pendiente(d.db, d.tenant.id, d.contacto.id, d.ahora)
    if c is None:
        return ""
    ctx = gw.contexto
    if c.estado == "esperando_verificacion" and ctx.cliente_id is None:
        ctx.al_verificar = lambda: _activar_comprobante(d, gw, c)  # se completa en cuanto se verifique la cédula
        return "\n\n" + pagos.nota_para_el_agente(c, ctx.nivel)
    return "\n\n" + _activar_comprobante(d, gw, c)
