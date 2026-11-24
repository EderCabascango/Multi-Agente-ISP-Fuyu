"""El Agente que usa el canal: coordina memoria, grafo, traspaso a humano y trazas."""

import logging

from sqlalchemy.orm import Session

from fuyu.agentes.base import SOLO_TEXTO
from fuyu.canales.whatsapp.mensajes import MensajeEntrante, Saliente, Texto
from fuyu.erp.cliente import FabricaErp, erp_de_tenant
from fuyu.nucleo.config import Settings, get_settings
from fuyu.nucleo.modelos import Contacto, Tenant
from fuyu.orquestador import traspaso, trazas
from fuyu.orquestador.grafo import Dependencias, construir_grafo
from fuyu.orquestador.historial import historial
from fuyu.orquestador.llm import ModeloLLM

log = logging.getLogger(__name__)

ERROR_TECNICO = ("Disculpe, mi estimado/a, tengo un inconveniente técnico en este momento. Una persona de nuestro "
                 "equipo le atenderá por este chat. 🙏")


class Orquestador:
    def __init__(self, llm: ModeloLLM, fabrica_erp: FabricaErp = erp_de_tenant, settings: Settings | None = None):
        self._llm = llm
        self._fabrica_erp = fabrica_erp
        self._settings = settings or get_settings()

    def responder(self, db: Session, tenant: Tenant, contacto: Contacto, mensaje: MensajeEntrante) -> list[Saliente]:
        if contacto.modo == "humano":
            return []  # una persona atiende este chat: el bot calla hasta que lo liberen
        if mensaje.texto is None:
            return [Texto(texto=SOLO_TEXTO)]  # voz e imágenes llegan en P5

        conversacion = f"{tenant.slug}-{contacto.id}-{mensaje.recibido:%Y%m%d}"
        with trazas.traza(tenant_slug=tenant.slug, contacto_id=contacto.id, conversacion=conversacion,
                          entrada=mensaje.texto) as registrar:
            try:
                final = self._correr(db, tenant, contacto, mensaje, conversacion)
            except Exception:
                log.exception("Falló el orquestador (tenant %s, contacto %s)", tenant.slug, contacto.id)
                db.rollback()
                final = {"traspaso": "Error técnico del modelo o de la plataforma", "respuesta": None, "tecnico": True}

            motivo = final.get("traspaso")
            textos = [final["respuesta"]] if final.get("respuesta") else []
            if motivo:
                traspaso.pasar_a_humano(db, contacto, motivo, mensaje.recibido)
                textos.append(ERROR_TECNICO if final.get("tecnico") else
                              traspaso.AVISO_MOLESTO if final.get("enojo") else traspaso.AVISO)
            else:
                db.commit()  # agente_activo
            registrar({"respuestas": textos, "traspaso": motivo, "agente": final.get("agente"),
                       "intencion": final["clasificacion"].intencion if final.get("clasificacion") else None})
            return [Texto(texto=t) for t in textos]

    def _correr(self, db, tenant, contacto, mensaje, conversacion) -> dict:
        previo = historial(db, tenant.id, contacto.id, excepto_wamid=mensaje.message_id,
                           limite=self._settings.historial_mensajes)
        grafo = construir_grafo(Dependencias(db, tenant, contacto, self._llm, self._fabrica_erp, self._settings,
                                             conversacion))
        return grafo.invoke({"texto": mensaje.texto, "historial": previo})
