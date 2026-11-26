"""El Agente que usa el canal: coordina memoria, grafo, traspaso a humano y trazas."""

import copy
import logging

from sqlalchemy import update
from sqlalchemy.orm import Session

from fuyu.agentes.base import SOLO_TEXTO
from fuyu.agentes.pagos import servicio as pagos
from fuyu.canales.whatsapp.cliente import ErrorWhatsApp, FabricaClientes, cliente_de_tenant
from fuyu.canales.whatsapp.mensajes import MensajeEntrante, Saliente, Texto, formato_whatsapp
from fuyu.canales.whatsapp.modelos import Mensaje
from fuyu.erp.cliente import FabricaErp, erp_de_tenant
from fuyu.nucleo.config import Settings, get_settings
from fuyu.nucleo.modelos import Contacto, Tenant
from fuyu.orquestador import audio, avisos, traspaso, trazas, uso
from fuyu.orquestador.limites import AVISAR, IGNORAR, Limitador
from fuyu.orquestador.grafo import Dependencias, construir_grafo
from fuyu.orquestador.historial import historial
from fuyu.orquestador.llm import ModeloLLM

log = logging.getLogger(__name__)

AUDIO_NO_DESCARGADO = "No pude abrir su nota de voz, mi estimado/a. ¿Podría enviarla de nuevo o escribirme su consulta? 🙏"
AUDIO_LARGO = "Su nota de voz es muy larga para mí, mi estimado/a. ¿Me resume su consulta por escrito o en un audio más corto? 🙏"
AUDIO_FORMATO = "No puedo procesar el formato de ese audio, mi estimado/a. ¿Me lo podría escribir, por favor? 🙏"
AUDIO_NO_ENTENDIDO = "No logré entender su audio, mi estimado/a. ¿Me lo podría escribir, por favor? 🙏"
LIMITE_RAPIDO = "Está enviando muchos mensajes seguidos, mi estimado/a. Démonos un momento y le sigo atendiendo. 🙏"
LIMITE_DE_USO = "En este momento no puedo atenderle de forma automática. Una persona de nuestro equipo le escribirá por este chat. 🙏"
AVISO_PRIVACIDAD = (
    "Hola 👋 Soy el asistente virtual de {isp}. Para atenderle guardamos esta conversación y los comprobantes que envíe, "
    "solo para gestionar su servicio, y los borramos pasado un tiempo. Sus mensajes de texto, audios e imágenes de "
    "comprobantes se procesan con servicios de inteligencia artificial y proveedores tecnológicos que pueden estar en "
    "otros países, bajo medidas de seguridad. Al continuar nos autoriza a tratar sus datos con esa finalidad. "
    "{politica} Puede pedirnos en cualquier momento que borremos sus datos.")
POLITICA_CON_ENLACE = "Nuestra política de privacidad: {url}."
POLITICA_SIN_ENLACE = "Si desea conocer nuestra política de privacidad, solicítela por este chat."
ERROR_TECNICO = ("Disculpe, mi estimado/a, tengo un inconveniente técnico en este momento. Intente de nuevo en un "
                 "momento; dejé anotado su caso para que una persona de nuestro equipo lo revise. 🙏")


class Orquestador:
    def __init__(
        self, llm: ModeloLLM, fabrica_erp: FabricaErp = erp_de_tenant, settings: Settings | None = None,
        fabrica_whatsapp: FabricaClientes = cliente_de_tenant, limitador: Limitador | None = None,
        normalizador=audio.normalizar,
    ):
        self._llm = llm
        self._fabrica_erp = fabrica_erp
        self._fabrica_whatsapp = fabrica_whatsapp
        self._normalizar_audio = normalizador
        self._settings = settings or get_settings()
        self._limitador = limitador or Limitador(self._settings.limite_mensajes_por_minuto,
                                                 self._settings.limite_mensajes_por_dia)

    def responder(self, db: Session, tenant: Tenant, contacto: Contacto, mensaje: MensajeEntrante) -> list[Saliente]:
        """Punto de entrada del canal: límites, medición del consumo y aviso de privacidad alrededor de la atención."""
        if contacto.modo == "humano":
            return []  # una persona atiende este chat: el bot calla hasta que lo liberen
        veredicto = self._limitador.revisar(tenant.id, contacto.telefono)
        if veredicto == IGNORAR:
            return []
        if veredicto == AVISAR:
            return [Texto(texto=LIMITE_RAPIDO)]
        medidor = uso.MedidorLLM(self._llm)
        yo = copy.copy(self)  # una copia por mensaje, para medir su consumo sin mezclarlo con el de otros hilos
        yo._llm = medidor
        if uso.excede_limite(db, tenant, mensaje.recibido):
            textos = yo._pasar_a_humano(db, tenant, contacto, "Límite mensual de uso del asistente alcanzado", mensaje, LIMITE_DE_USO)
        else:
            textos = yo._atencion(db, tenant, contacto, mensaje)
        uso.registrar(db, tenant.id, mensaje.recibido, medidor, mensajes=1 if medidor.llamadas else 0)
        if textos and self._settings.aviso_privacidad_activo and contacto.aviso_privacidad_en is None:
            politica = (POLITICA_CON_ENLACE.format(url=tenant.politica_privacidad_url) if tenant.politica_privacidad_url
                        else POLITICA_SIN_ENLACE)
            textos.insert(0, Texto(texto=AVISO_PRIVACIDAD.format(isp=tenant.nombre, politica=politica)))
            contacto.aviso_privacidad_en = mensaje.recibido
            db.commit()
        return textos

    def _pasar_a_humano(self, db, tenant, contacto, motivo: str, mensaje, *textos: str) -> list[Saliente]:
        traspaso.pasar_a_humano(db, contacto, motivo, mensaje.recibido)
        avisos.notificar_traspaso(tenant, contacto, motivo)
        return [Texto(texto=t) for t in textos]

    def _atencion(self, db: Session, tenant: Tenant, contacto: Contacto, mensaje: MensajeEntrante) -> list[Saliente]:
        es_comprobante = mensaje.tipo == "image" and "pagos" in tenant.agentes
        es_voz = mensaje.tipo == "audio" and mensaje.media_id is not None
        if mensaje.texto is None and not (es_comprobante or es_voz):
            return [Texto(texto=SOLO_TEXTO)]  # stickers, videos, documentos...

        if "pagos" in tenant.agentes and pagos.es_pie_del_comprobante(db, tenant.id, contacto.id, mensaje):
            return []  # «pago de noviembre» escrito justo tras la foto: ya se respondió a la foto; queda en el historial

        conversacion = f"{tenant.slug}-{contacto.id}-{mensaje.recibido:%Y%m%d}"
        with trazas.traza(tenant_slug=tenant.slug, contacto_id=contacto.id, conversacion=conversacion,
                          entrada=mensaje.texto or f"[{mensaje.tipo}]") as registrar:
            try:
                final = self._atender(db, tenant, contacto, mensaje, conversacion, es_comprobante)
            except Exception:
                log.exception("Falló el orquestador (tenant %s, contacto %s)", tenant.slug, contacto.id)
                db.rollback()
                final = {"traspaso": "Error técnico del modelo o de la plataforma", "respuesta": None, "tecnico": True}

            motivo = final.get("traspaso")
            textos = [formato_whatsapp(final["respuesta"])] if final.get("respuesta") else []
            if motivo and (final.get("silenciar") or final.get("enojo")):  # lo pidió, está molesto o es legal: el bot calla
                aviso = traspaso.AVISO_MOLESTO if final.get("enojo") else traspaso.AVISO
                salida = self._pasar_a_humano(db, tenant, contacto, motivo, mensaje, *textos, aviso)
            elif motivo:  # una persona debe revisarlo, pero el bot sigue atendiendo
                db.commit()
                if traspaso.anotar_para_revision(db, contacto, motivo, mensaje.recibido):
                    avisos.notificar_traspaso(tenant, contacto, motivo)
                if final.get("tecnico"):
                    textos = [ERROR_TECNICO]
                salida = [Texto(texto=t) for t in textos or [traspaso.AVISO_REVISION]]
            else:
                db.commit()  # agente_activo
                salida = [Texto(texto=t) for t in textos]
            registrar({"respuestas": [t.texto for t in salida], "traspaso": motivo, "agente": final.get("agente"),
                       "intencion": final["clasificacion"].intencion if final.get("clasificacion") else None})
            return salida

    def _atender(self, db, tenant, contacto, mensaje, conversacion, es_comprobante: bool) -> dict:
        if mensaje.tipo == "audio":
            transcrito = self._transcribir(db, tenant, mensaje)
            if isinstance(transcrito, str):  # no se pudo: se le pide al cliente que escriba
                return {"respuesta": transcrito}
            mensaje = transcrito
        if es_comprobante:
            return self._correr_imagen(db, tenant, contacto, mensaje, conversacion)
        return self._correr(db, tenant, contacto, mensaje, conversacion)

    def _transcribir(self, db: Session, tenant: Tenant, mensaje: MensajeEntrante) -> MensajeEntrante | str:
        """Nota de voz -> texto, y desde ahí es un mensaje de texto más. El audio no se guarda: solo su transcripción."""
        try:
            contenido, mime = self._fabrica_whatsapp(tenant).descargar_media(mensaje.media_id)
        except ErrorWhatsApp as e:
            log.warning("No se pudo descargar el audio %s: %s", mensaje.media_id, e)
            return AUDIO_NO_DESCARGADO
        if len(contenido) > self._settings.audio_max_bytes:
            return AUDIO_LARGO
        try:
            contenido, mime = self._normalizar_audio(contenido, mime)  # AMR/AAC/OGG -> WAV con ffmpeg
        except audio.AudioNoSoportado as e:
            log.warning("Audio no soportado (%s): %s", mensaje.media_id, e)
            return AUDIO_FORMATO
        texto = (self._llm.transcribir(contenido, mime) or "").strip()
        if not texto:
            return AUDIO_NO_ENTENDIDO
        db.execute(update(Mensaje).where(Mensaje.tenant_id == tenant.id, Mensaje.wa_message_id == mensaje.message_id)
                   .values(texto=texto, datos={"transcrito": True}))
        db.commit()
        return mensaje.model_copy(update={"texto": texto})

    def _correr(self, db, tenant, contacto, mensaje, conversacion, forzar_agente: str | None = None) -> dict:
        previo = historial(db, tenant.id, contacto.id, excepto_wamid=mensaje.message_id,
                           limite=self._settings.historial_mensajes)
        grafo = construir_grafo(Dependencias(db, tenant, contacto, self._llm, self._fabrica_erp, self._settings,
                                             conversacion, mensaje.recibido, fabrica_whatsapp=self._fabrica_whatsapp))
        estado = {"texto": mensaje.texto or "[El cliente envió la imagen de un comprobante de pago]", "historial": previo}
        if forzar_agente:
            estado["agente"] = forzar_agente
        return grafo.invoke(estado)

    def _correr_imagen(self, db, tenant, contacto, mensaje, conversacion) -> dict:
        """Comprobante: la plataforma lo lee y valida; solo si es utilizable sigue el agente de pagos."""
        r = pagos.procesar_imagen(db, tenant, contacto, mensaje, whatsapp=self._fabrica_whatsapp(tenant),
                                  erp=self._fabrica_erp(tenant), llm=self._llm, settings=self._settings)
        if r.tipo == "respuesta":
            return {"respuesta": r.texto}
        if r.tipo == "traspaso":
            return {"traspaso": r.motivo}
        return self._correr(db, tenant, contacto, mensaje, conversacion, forzar_agente="pagos")
