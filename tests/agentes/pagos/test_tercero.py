"""Escenarios con terceros: el número que escribe es el canal, no la identidad."""

from sqlalchemy import select

from fuyu.agentes.pagos.modelos import Comprobante
from fuyu.nucleo.modelos import Contacto
from fuyu.orquestador.llm import RespuestaLLM
from tests.agentes.pagos.conftest import chat, cuentas, imagen_msg, lectura, texto_msg, wa  # noqa: F401  (fixtures)
from tests.conftest import tenant_id
from tests.orquestador.conftest import erp_mock, isp_completo  # noqa: F401
from tests.orquestador.fake import ModeloFalso, clasif, dice, llama

MARIA = "593982892471"  # el número registrado del cliente 1
HIJO = "593987654300"  # no está registrado en el ERP: es el celular de Diego, el hijo
VECINA = "593981112233"


def comprobantes(db) -> list[Comprobante]:
    db.expire_all()
    return list(db.scalars(select(Comprobante).order_by(Comprobante.id)))


def resultados_de_herramientas(llm, llamada: int) -> str:
    return " ".join(m["content"] for m in llm.de("grande")[llamada]["mensajes"] if m.get("role") == "tool")


def test_el_hijo_paga_por_el_papa_desde_su_propio_numero(chat, db, erp_mock, cuentas):
    llm = ModeloFalso(
        pequeno=[clasif("pago"), clasif("pago")],
        grande=[
            RespuestaLLM(texto=lectura()),  # lectura del comprobante
            dice("Recibí el comprobante. ¿A nombre de qué titular es el pago? Necesito su cédula."),
            llama("verificar_cedula", {"cedula": "1802345678", "nombre_de_quien_escribe": "Diego", "relacion": "hijo"}),
            dice("Gracias. Leí: Banco Pichincha, TX-778899, $70.00. ¿Son correctos?"),
            llama("registrar_comprobante", {"cliente_confirmo": True}),
            dice("Listo, el pago quedó pendiente de validación por cobranza."),
        ])
    c = chat(llm)

    # 1. Manda la foto: se lee y se guarda, pero todavía no se valida contra ningún cliente
    [r] = c.enviar(imagen_msg(telefono=HIJO))
    assert "cédula" in r
    [fila] = comprobantes(db)
    assert fila.estado == "esperando_verificacion" and fila.validaciones == {} and fila.pago is None
    assert db.query(Contacto).filter_by(telefono=HIJO).one().modo == "bot"  # no pasó a una persona
    assert erp_mock.buscar_pagos(nro_transaccion="TX-778899") == []

    # 2. Da la cédula del papá: al verificar, la plataforma valida el comprobante contra ese cliente
    [r] = c.enviar(texto_msg("La cédula del titular es 1802345678, soy Diego, su hijo", HIJO, "w2"))
    assert "¿Son correctos?" in r
    herramienta = resultados_de_herramientas(llm, 3)
    assert '"verificado": true' in herramienta and '"nivel": "basica"' in herramienta and "comprobante_pendiente" in herramienta
    assert "cubre toda su deuda" not in herramienta and "es un abono" not in herramienta  # ni una pista de su saldo
    assert comprobantes(db)[0].estado == "pendiente_confirmacion"

    # 3. Confirma: queda registrado, pendiente de validación, con quién lo reportó
    [r] = c.enviar(texto_msg("sí, correcto", HIJO, "w3"))
    assert "pendiente de validación" in r
    [pago] = erp_mock.buscar_pagos(nro_transaccion="TX-778899")
    assert (pago.cliente_id, pago.estado) == (1, "pendiente_validacion")
    quien = pago.validaciones["quien_reporta"]
    assert (quien["telefono_origen"], quien["nombre_declarado"], quien["relacion_declarada"]) == (HIJO, "Diego", "hijo")
    assert quien["nivel_verificacion"] == "basica" and quien["numero_registrado_del_cliente"] is False
    assert comprobantes(db)[0].estado == "registrado"


def test_el_comprobante_del_tercero_con_una_transaccion_ajena_pasa_a_una_persona_al_verificar(chat, db, erp_mock, cuentas):
    """Si al verificar resulta que la transacción ya es de otro cliente, no se registra: se pasa a una persona."""
    from fuyu.erp.contrato import PagoIn
    from tests.conftest import AHORA
    erp_mock.registrar_pago(PagoIn(cliente_id=4, monto=35, fecha_pago=AHORA.date(), banco="Banco Pichincha",
                                   nro_transaccion="TX-778899"))
    llm = ModeloFalso(
        pequeno=[clasif("pago")],
        grande=[RespuestaLLM(texto=lectura()), dice("¿Cuál es la cédula del titular?"),
                llama("verificar_cedula", {"cedula": "1802345678", "relacion": "hijo"}),
                llama("pasar_a_humano", {"motivo": "Comprobante de otro cliente"})])
    c = chat(llm)
    c.enviar(imagen_msg(telefono=HIJO))
    c.enviar(texto_msg("1802345678", HIJO, "w2"))
    assert "pasar_a_humano" in resultados_de_herramientas(llm, 3)  # la plataforma le indica al agente qué hacer
    assert comprobantes(db)[0].estado == "bloqueado" and erp_mock.buscar_pagos(nro_transaccion="TX-778899")[0].cliente_id == 4


def test_la_vecina_no_puede_ver_el_saldo_de_un_cliente_aunque_sepa_su_cedula(chat, db, cuentas):
    llm = ModeloFalso(
        pequeno=[clasif("deuda")],
        grande=[llama("verificar_cedula", {"cedula": "0509876543", "relacion": "vecina"}),
                llama("consultar_estado_cuenta", id="call-2"),
                dice("Por seguridad no puedo darle saldos. Puedo ayudarle a registrar un pago.")])
    c = chat(llm)
    [r] = c.enviar(texto_msg("¿cuánto debe mi vecino Carlos?", VECINA, "v1"))
    assert "no puedo darle saldos" in r
    rechazo = resultados_de_herramientas(llm, 2)
    assert "verificacion_requerida" in rechazo and '"deuda_total"' not in rechazo and '"facturas_pendientes"' not in rechazo


def test_una_cedula_que_no_existe_no_revela_nada(chat, db):
    llm = ModeloFalso(
        pequeno=[clasif("deuda")],
        grande=[llama("verificar_cedula", {"cedula": "1799999999", "relacion": "vecina"}),
                dice("No pude verificar ese dato; ¿puede revisar la cédula del titular?")])
    chat(llm).enviar(texto_msg("quiero pagar la factura de mi vecino", VECINA, "v1"))
    resultado = resultados_de_herramientas(llm, 1)
    assert "no_verificado" in resultado and "no diga si el cliente existe" in resultado.lower()
    assert "Pérez" not in resultado and "Toapanta" not in resultado


def test_el_sistema_no_pasa_a_nadie_a_una_persona_solo_por_no_estar_registrado(chat, db):
    llm = ModeloFalso(pequeno=[clasif("soporte")], grande=[dice("¿De qué titular es el servicio? Necesito su cédula.")])
    chat(llm).enviar(texto_msg("no hay internet en la casa de mi papá", HIJO, "h1"))
    sistema = llm.de("grande")[0]["mensajes"][0]["content"]
    assert "NO está verificado" in sistema and "verificar_cedula" in sistema
    assert db.query(Contacto).filter_by(tenant_id=tenant_id(), telefono=HIJO).one().modo == "bot"


def test_el_titular_manda_el_comprobante_desde_su_numero_sin_dar_la_cedula(chat, db, erp_mock, cuentas):
    llm = ModeloFalso(
        pequeno=[clasif("pago")],
        grande=[RespuestaLLM(texto=lectura()), dice("Leí: Banco Pichincha, TX-778899, $70.00. ¿Son correctos?"),
                llama("registrar_comprobante", {"cliente_confirmo": True}), dice("Listo, quedó pendiente de validación.")])
    c = chat(llm)
    c.enviar(imagen_msg(telefono=MARIA))
    nota = llm.de("grande")[1]["mensajes"][0]["content"]
    assert "posible titular" in nota and "SIN pedirle la cédula" in nota
    assert "cubre toda su deuda" not in nota  # sin cédula ni código no se habla de la deuda, ni siquiera de si el monto la cubre
    assert comprobantes(db)[0].estado == "pendiente_confirmacion"

    c.enviar(texto_msg("sí, correcto", MARIA, "w2"))
    [pago] = erp_mock.buscar_pagos(nro_transaccion="TX-778899")
    assert (pago.cliente_id, pago.estado) == (1, "pendiente_validacion")
    quien = pago.validaciones["quien_reporta"]
    assert (quien["nivel_verificacion"], quien["numero_registrado_del_cliente"], quien["relacion_declarada"]) == ("numero", True, "titular")


def test_si_el_modelo_dice_que_envio_un_codigo_sin_enviarlo_se_corrige(chat, db, wa):
    llm = ModeloFalso(
        pequeno=[clasif("deuda")],
        grande=[llama("verificar_cedula", {"cedula": "0509876543"}),
                dice("Le enviamos un código al WhatsApp registrado. Cuando lo reciba, escríbalo aquí.")])
    [r] = chat(llm).enviar(texto_msg("¿cuánto debo?", VECINA, "v1"))
    assert "no pude enviar el código" in r  # sin plantilla de Meta y fuera de la ventana: no se pudo, y se dice la verdad
