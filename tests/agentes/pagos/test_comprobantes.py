"""Agente de pagos con comprobantes: lectura, validaciones antifraude, confirmación y registro."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from fuyu.agentes.pagos import imagen
from fuyu.agentes.pagos.modelos import Comprobante
from fuyu.agentes.pagos.servicio import NO_ES_COMPROBANTE, NO_LEGIBLE, purgar_imagenes_vencidas
from fuyu.erp.contrato import PagoIn
from fuyu.nucleo.modelos import Contacto
from tests.agentes.pagos.conftest import AHORA, CARLOS, MARIA, imagen_de, imagen_msg, lectura, texto_msg
from tests.conftest import tenant_id
from tests.orquestador.fake import ModeloFalso, clasif, dice, llama
from fuyu.orquestador.llm import RespuestaLLM


def comprobantes(db) -> list[Comprobante]:
    db.expire_all()
    return list(db.scalars(select(Comprobante).order_by(Comprobante.id)))


def contacto(db, telefono=MARIA) -> Contacto:
    db.expire_all()
    return db.scalars(select(Contacto).where(Contacto.tenant_id == tenant_id(), Contacto.telefono == telefono)).one()


def sistema(llm: ModeloFalso, n: int) -> str:
    return llm.de("grande")[n]["mensajes"][0]["content"]


# ---------- Imágenes ----------

def test_hash_perceptual_resiste_recompresion_y_distingue_imagenes():
    a, a_comprimida, b = imagen_de(1), imagen_de(1, calidad=40), imagen_de(2)
    assert imagen.distancia(imagen.hash_perceptual(a), imagen.hash_perceptual(a_comprimida)) <= imagen.UMBRAL_SIMILAR
    assert imagen.distancia(imagen.hash_perceptual(a), imagen.hash_perceptual(b)) > imagen.UMBRAL_SIMILAR


def test_solo_se_aceptan_imagenes_reales():
    assert imagen.validar(imagen_de(1)) == "image/jpeg"
    assert imagen.validar(imagen_de(1, "PNG")) == "image/png"
    for basura in (b"%PDF-1.4 no soy una imagen", b"", imagen_de(1)[:50]):
        with pytest.raises(imagen.ImagenInvalida):
            imagen.validar(basura)


# ---------- Flujo completo ----------

def test_comprobante_confirmado_se_registra_pendiente_con_sus_validaciones(chat, db, erp_mock, cuentas, verificado):
    verificado()
    llm = ModeloFalso(
        pequeno=[clasif("pago")],
        grande=[RespuestaLLM(texto=lectura()),
                dice("Recibí su comprobante de $70.00. ¿Los datos son correctos?"),
                llama("registrar_comprobante", {"cliente_confirmo": True}),
                dice("Listo, su pago quedó pendiente de validación.")])
    c = chat(llm)

    [r] = c.enviar(imagen_msg())
    assert "¿Los datos son correctos?" in r
    nota = sistema(llm, 1)
    assert "Banco Pichincha" in nota and "TX-778899" in nota and "registrar_comprobante" in nota
    assert "riesgo" in nota.lower() and "No mencione riesgos" in nota  # instrucción de no revelarlo
    [fila] = comprobantes(db)
    assert fila.estado == "pendiente_confirmacion" and fila.riesgo == 0 and fila.imagen

    [r] = c.enviar(texto_msg("sí, correcto"))
    assert r == "Listo, su pago quedó pendiente de validación."
    [pago] = erp_mock.buscar_pagos(nro_transaccion="TX-778899")
    assert (pago.cliente_id, pago.estado, pago.origen, pago.riesgo) == (1, "pendiente_validacion", "whatsapp", 0)
    assert pago.hash_imagen == fila.hash_imagen
    assert pago.validaciones["monto_vs_deuda"] == "total" and pago.validaciones["extraido"]["banco"] == "Banco Pichincha"
    quien = pago.validaciones["quien_reporta"]  # quién lo reportó, desde qué número y con qué verificación
    assert (quien["telefono_origen"], quien["relacion_declarada"], quien["nivel_verificacion"]) == (MARIA, "titular", "basica")
    fila = comprobantes(db)[0]
    assert fila.estado == "registrado" and fila.pago_id == pago.id


def test_el_modelo_no_puede_cambiar_los_datos_del_comprobante(chat, db, erp_mock, cuentas, verificado):
    verificado()
    llm = ModeloFalso(
        pequeno=[clasif("pago")],
        grande=[RespuestaLLM(texto=lectura()), dice("¿Correcto?"),
                llama("registrar_comprobante", {"cliente_confirmo": True, "monto": "1.00", "riesgo": 0}),
                dice("No pude registrarlo.")])
    c = chat(llm)
    c.enviar(imagen_msg())
    c.enviar(texto_msg("sí"))
    rechazo = llm.de("grande")[3]["mensajes"][-1]["content"]
    assert "argumentos_invalidos" in rechazo
    assert erp_mock.buscar_pagos(nro_transaccion="TX-778899") == []


def test_confirmar_sin_comprobante_pendiente_falla(chat, erp_mock, verificado):
    verificado()
    llm = ModeloFalso(pequeno=[clasif("pago")],
                      grande=[llama("registrar_comprobante", {"cliente_confirmo": True}), dice("No hay comprobante.")])
    chat(llm).enviar(texto_msg("registre mi pago"))
    assert "sin_comprobante" in llm.de("grande")[1]["mensajes"][-1]["content"]


def test_la_misma_imagen_del_mismo_cliente_no_se_vuelve_a_leer(chat, db, cuentas, verificado):
    verificado()
    llm = ModeloFalso(grande=[RespuestaLLM(texto=lectura()), dice("¿Correcto?")])
    c = chat(llm)
    c.enviar(imagen_msg(wamid="w1"))
    [r] = c.enviar(imagen_msg(wamid="w2"))
    assert "Ya recibí ese comprobante" in r
    assert len(llm.llamadas) == 2  # una lectura y una respuesta del agente: la segunda imagen no consultó al modelo
    assert len(comprobantes(db)) == 1


# ---------- Antifraude ----------

def test_imagen_de_otro_cliente_pasa_a_una_persona_sin_registrar(chat, db, wa, erp_mock, cuentas, verificado):
    verificado(MARIA, 1)
    verificado(CARLOS, 4)
    wa.medios["m1b"] = wa.medios["m1"]
    llm = ModeloFalso(pequeno=[clasif("pago")],
                      grande=[RespuestaLLM(texto=lectura()), dice("¿Correcto?"),
                              RespuestaLLM(texto=lectura(nro_transaccion="TX-OTRO"))])
    c = chat(llm)
    c.enviar(imagen_msg("m1", MARIA))
    [r] = c.enviar(imagen_msg("m1b", CARLOS))
    assert "persona de nuestro equipo" in r
    carlos = contacto(db, CARLOS)
    assert carlos.modo == "bot" and carlos.traspaso_en and "otro cliente" in carlos.traspaso_motivo  # a revisión, sin callar al bot
    assert [c.estado for c in comprobantes(db)] == ["pendiente_confirmacion", "bloqueado"]
    assert comprobantes(db)[1].riesgo >= 80
    assert erp_mock.buscar_pagos(nro_transaccion="TX-OTRO") == []


def test_transaccion_ya_usada_por_otro_cliente_pasa_a_una_persona(chat, db, erp_mock, cuentas, verificado):
    verificado()
    erp_mock.registrar_pago(PagoIn(cliente_id=4, monto=35, fecha_pago=AHORA.date(), banco="Banco Pichincha",
                                   nro_transaccion="TX-778899"))
    llm = ModeloFalso(grande=[RespuestaLLM(texto=lectura())])
    [r] = chat(llm).enviar(imagen_msg())
    assert "persona de nuestro equipo" in r
    assert "otro cliente" in contacto(db).traspaso_motivo


def test_transaccion_ya_registrada_a_su_nombre_se_le_avisa(chat, db, erp_mock, cuentas, verificado):
    verificado()
    erp_mock.registrar_pago(PagoIn(cliente_id=1, monto=35, fecha_pago=AHORA.date(), banco="Banco Pichincha",
                                   nro_transaccion="TX-778899"))
    llm = ModeloFalso(grande=[RespuestaLLM(texto=lectura())])
    [r] = chat(llm).enviar(imagen_msg())
    assert "ya está registrado a su nombre" in r and contacto(db).modo == "bot"
    assert comprobantes(db)[0].estado == "repetido"


def test_cuenta_ajena_y_fecha_futura_suben_el_riesgo_pero_no_aprueban_ni_bloquean(chat, db, erp_mock, cuentas, verificado):
    verificado()
    llm = ModeloFalso(grande=[RespuestaLLM(texto=lectura(cuenta_destino="****9999", fecha="2026-11-20")),
                              dice("¿Correcto?")])
    chat(llm).enviar(imagen_msg())
    [fila] = comprobantes(db)
    codigos = {h["codigo"] for h in fila.validaciones["hallazgos"]}
    assert codigos == {"cuenta_ajena", "fecha_futura"} and fila.riesgo == 90
    assert fila.validaciones["nivel"] == "alto" and fila.estado == "pendiente_confirmacion"
    assert "90" not in sistema(llm, 1)  # el puntaje no llega al modelo


def test_monto_parcial_y_excedente_se_clasifican(chat, db, erp_mock, cuentas, verificado):
    verificado(fuerte=True)
    deuda = erp_mock.estado_cuenta(1).deuda_total
    llm = ModeloFalso(grande=[RespuestaLLM(texto=lectura(monto=float(deuda) - 5)), dice("ok")])
    chat(llm).enviar(imagen_msg())
    assert comprobantes(db)[0].validaciones["monto_vs_deuda"] == "parcial"
    assert "abono" in sistema(llm, 1)  # con verificación fuerte sí se puede hablar de la deuda


def test_sin_cuentas_configuradas_el_destino_no_se_puede_verificar(chat, db, verificado):
    verificado()
    llm = ModeloFalso(grande=[RespuestaLLM(texto=lectura()), dice("ok")])
    chat(llm).enviar(imagen_msg())
    assert [h["codigo"] for h in comprobantes(db)[0].validaciones["hallazgos"]] == ["cuentas_no_configuradas"]


def test_lectura_dudosa_suma_riesgo(chat, db, cuentas, verificado):
    verificado()
    llm = ModeloFalso(grande=[RespuestaLLM(texto=lectura(confianza=0.4)), dice("ok")])
    chat(llm).enviar(imagen_msg())
    assert comprobantes(db)[0].riesgo == 25


# ---------- Imágenes que no sirven ----------

def test_imagen_que_no_es_comprobante(chat, db):
    llm = ModeloFalso(grande=[RespuestaLLM(texto=lectura(es_comprobante=False))])
    assert chat(llm).enviar(imagen_msg()) == [NO_ES_COMPROBANTE]
    assert comprobantes(db) == []


def test_comprobante_ilegible_pide_otra_foto(chat):
    llm = ModeloFalso(grande=[RespuestaLLM(texto=lectura(legible=False))])
    assert chat(llm).enviar(imagen_msg()) == [NO_LEGIBLE]


def test_respuesta_invalida_del_modelo_de_vision_cuenta_como_ilegible(chat):
    llm = ModeloFalso(grande=[RespuestaLLM(texto="no es json")])
    assert chat(llm).enviar(imagen_msg()) == [NO_LEGIBLE]


def test_archivo_que_no_es_imagen_o_que_no_se_descarga(chat, wa):
    wa.medios["pdf"] = (b"%PDF-1.4", "application/pdf")
    llm = ModeloFalso()
    c = chat(llm)
    for media in ("pdf", "no-existe"):
        [r] = c.enviar(imagen_msg(media, wamid=f"w-{media}"))
        assert "enviarla de nuevo" in r
    assert llm.llamadas == []


def test_comprobante_incompleto_pide_los_datos_por_escrito(chat, db, erp_mock, cuentas, verificado):
    verificado()
    llm = ModeloFalso(pequeno=[clasif("pago")],
                      grande=[RespuestaLLM(texto=lectura(nro_transaccion=None)), dice("No pude leer el número, ¿me lo escribe?"),
                              llama("registrar_comprobante", {"cliente_confirmo": True}), dice("fallo")])
    c = chat(llm)
    c.enviar(imagen_msg())
    assert "no se pudo leer: número de transacción" in sistema(llm, 1)
    assert comprobantes(db)[0].estado == "incompleto" and comprobantes(db)[0].pago is None
    c.enviar(texto_msg("el número es TX-1"))
    assert "sin_comprobante" in llm.de("grande")[3]["mensajes"][-1]["content"]  # no hay nada que registrar aún


def test_numero_no_registrado_con_comprobante_pide_la_cedula_en_vez_de_pasar_a_una_persona(chat, db, cuentas):
    """Un familiar escribe desde su propio número: el comprobante se guarda leído, sin validar, y se pregunta de qué titular es."""
    llm = ModeloFalso(grande=[RespuestaLLM(texto=lectura()), dice("¿A nombre de qué titular es el pago? Necesito su cédula.")])
    [r] = chat(llm).enviar(imagen_msg(telefono="593987654300"))
    assert "cédula" in r
    c = contacto(db, "593987654300")
    assert c.modo == "bot" and c.traspaso_motivo is None
    [fila] = comprobantes(db)
    assert fila.estado == "esperando_verificacion" and fila.pago is None and fila.validaciones == {}
    nota = sistema(llm, 1)
    assert "verificar_cedula" in nota and "Todavía no se sabe" in nota


def test_isp_sin_modulo_de_pagos_sigue_pidiendo_texto(chat, db, isp_completo):
    from fuyu.agentes.base import SOLO_TEXTO
    isp_completo.agentes = ["ventas"]
    db.commit()
    llm = ModeloFalso()
    assert chat(llm).enviar(imagen_msg()) == [SOLO_TEXTO] and llm.llamadas == []


# ---------- Retención ----------

def test_la_imagen_se_borra_al_vencer_pero_se_conserva_el_hash(chat, db, cuentas, verificado):
    verificado()
    llm = ModeloFalso(grande=[RespuestaLLM(texto=lectura()), dice("ok")])
    chat(llm).enviar(imagen_msg())
    fila = comprobantes(db)[0]
    assert fila.expira == AHORA + timedelta(days=30)
    assert purgar_imagenes_vencidas(db, AHORA + timedelta(days=29)) == 0
    assert purgar_imagenes_vencidas(db, AHORA + timedelta(days=31)) == 1
    fila = comprobantes(db)[0]
    assert fila.imagen is None and fila.hash_imagen and fila.extraido["banco"] == "Banco Pichincha"


def test_cuenta_enmascarada_de_ventanilla_se_compara_posicion_por_posicion():
    from fuyu.agentes.pagos.comprobante import cuenta_coincide
    cuentas = [{"cuenta": "2204554909"}]
    assert cuenta_coincide("22XXXXXX09", cuentas) and cuenta_coincide("*** *** 4909", cuentas)
    assert not cuenta_coincide("22XXXXXX10", cuentas) and not cuenta_coincide("*** 4910", cuentas) and not cuenta_coincide(None, cuentas)
