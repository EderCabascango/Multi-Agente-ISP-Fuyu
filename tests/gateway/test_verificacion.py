"""Niveles de verificación: el número de WhatsApp es el canal, no la identidad."""

import re
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from fuyu.canales.whatsapp.cliente import ClienteSimulado
from fuyu.gateway.modelos import LlamadaHerramienta
from fuyu.identidad import servicio as identidad
from fuyu.identidad.modelos import Verificacion
from fuyu.nucleo.config import get_settings
from tests.gateway.conftest import CARLOS, MARIA, verificar

T0 = datetime(2026, 11, 11, 15, 0, tzinfo=timezone.utc)
TERCERO = "593987654300"  # un número que no está registrado en el ERP (por ejemplo, el hijo)
PAGO = {"monto": "35.00", "fecha_pago": "2026-11-11", "banco": "Banco Pichincha", "nro_transaccion": "TX-7001"}


@pytest.fixture
def wa():
    return ClienteSimulado()


@pytest.fixture
def conversacion(gateway, wa):
    """conversacion(telefono) -> gateway de pagos con reloj fijo y WhatsApp simulado (para el código de un solo uso)."""

    def crear(telefono: str = TERCERO, agente: str = "pagos", conversacion: str = "c1"):
        gw = gateway(agente, telefono=telefono, conversacion=conversacion)
        gw.contexto.ahora, gw.contexto.whatsapp = T0, wa
        return gw

    return crear


def codigo_enviado(wa) -> str:
    return re.search(r"\b(\d{6})\b", wa.textos()[-1]).group(1)


# ---------- Cédula (nivel básico) ----------

def test_un_tercero_verifica_con_la_cedula_y_queda_registrado_quien_es(conversacion, db):
    gw = conversacion(TERCERO)
    r = gw.ejecutar("verificar_cedula", {"cedula": "1802345678", "nombre_de_quien_escribe": "Diego", "relacion": "hijo"})
    assert r.ok and r.datos["nivel"] == "basica" and r.datos["el_numero_es_el_registrado"] is False
    assert r.datos["titular"] == "María" and "nombre" not in r.datos  # solo el nombre de pila
    [v] = db.scalars(select(Verificacion)).all()
    assert (v.cliente_id, v.nombre_declarado, v.relacion, v.coincide_numero) == (1, "Diego", "hijo", False)


def test_el_tercero_con_nivel_basico_registra_un_pago_pero_no_ve_saldos(conversacion, erp_mock):
    gw = conversacion(TERCERO)
    verificar(gw, "1802345678", nombre_de_quien_escribe="Diego", relacion="hijo")
    assert gw.ejecutar("consultar_estado_cuenta").codigo == "verificacion_requerida"
    pago = gw.ejecutar("registrar_pago", PAGO)
    assert pago.ok and pago.datos["estado"] == "pendiente_validacion" and pago.datos["cliente_id"] == 1
    quien = erp_mock.buscar_pagos(nro_transaccion="TX-7001")[0].validaciones["quien_reporta"]
    assert (quien["telefono_origen"], quien["nombre_declarado"], quien["relacion_declarada"]) == (TERCERO, "Diego", "hijo")
    assert quien["numero_registrado_del_cliente"] is False and quien["nivel_verificacion"] == "basica"


def test_el_titular_con_su_propio_numero_se_reconoce_pero_igual_debe_dar_la_cedula(conversacion):
    gw = conversacion(MARIA)
    assert gw.ejecutar("consultar_servicio").codigo == "verificacion_requerida"  # el número solo no basta
    r = verificar(gw)
    assert r.datos["el_numero_es_el_registrado"] is True
    assert gw.contexto.verificacion.relacion == "titular"
    assert gw.ejecutar("consultar_servicio").ok


def test_el_servicio_no_expone_ip_equipo_ni_desde_cuando_esta_suspendido(conversacion):
    gw = conversacion(TERCERO)
    verificar(gw, "0501234567")  # cliente 3: suspendido por deuda
    r = gw.ejecutar("consultar_servicio")
    assert r.ok and set(r.datos) == {"plan", "estado", "zona"} and r.datos["estado"] == "suspendido_por_deuda"


def test_una_cedula_que_no_existe_y_una_con_formato_invalido_responden_igual(conversacion):
    gw = conversacion(TERCERO)
    inexistente = gw.ejecutar("verificar_cedula", {"cedula": "1799999999"})
    mal_formato = gw.ejecutar("verificar_cedula", {"cedula": "12345"})
    assert (inexistente.codigo, inexistente.mensaje) == (mal_formato.codigo, mal_formato.mensaje) == (
        "no_verificado", inexistente.mensaje)
    assert "existe" in inexistente.mensaje  # la instrucción al agente: no decir si existe ni dar pistas
    assert gw.contexto.cliente_id is None and gw.contexto.nivel == "ninguno"


def test_varias_cedulas_erradas_bloquean_el_numero_hasta_que_pasa_el_tiempo(conversacion, db):
    gw = conversacion(TERCERO)
    fallos = get_settings().verif_max_fallos_cedula
    for i in range(fallos):
        assert gw.ejecutar("verificar_cedula", {"cedula": f"17999999{i:02d}"}).codigo == "no_verificado"
    # Aun con una cédula correcta, el número sigue bloqueado: así no se prueban cédulas una tras otra
    assert gw.ejecutar("verificar_cedula", {"cedula": "1802345678"}).codigo == "verificacion_bloqueada"
    assert gw.contexto.cliente_id is None
    gw.contexto.ahora = T0 + timedelta(minutes=get_settings().verif_bloqueo_min + 1)
    assert gw.ejecutar("verificar_cedula", {"cedula": "1802345678"}).ok


def test_acertar_reinicia_el_contador_de_fallos(conversacion):
    gw = conversacion(TERCERO)
    for _ in range(get_settings().verif_max_fallos_cedula - 1):
        gw.ejecutar("verificar_cedula", {"cedula": "1799999999"})
    assert gw.ejecutar("verificar_cedula", {"cedula": "1802345678"}).ok
    gw.ejecutar("verificar_cedula", {"cedula": "1799999999"})
    assert gw.contexto.contacto.verif_fallos == 1  # empezó de cero


def test_un_cliente_distinto_no_hereda_la_verificacion_de_otro(conversacion, db):
    a, b = conversacion(TERCERO, conversacion="a"), conversacion(CARLOS, conversacion="b")
    verificar(a, "1802345678")
    assert b.ejecutar("consultar_servicio").codigo == "verificacion_requerida"
    assert len(db.scalars(select(Verificacion)).all()) == 1


def test_la_verificacion_basica_vence(conversacion, db):
    gw = conversacion(TERCERO)
    verificar(gw, "1802345678")
    s = get_settings()
    v = gw.contexto.verificacion
    assert identidad.nivel_de(v, T0 + timedelta(hours=s.verif_vigencia_basica_horas - 1), s) == "basica"
    assert identidad.nivel_de(v, T0 + timedelta(hours=s.verif_vigencia_basica_horas + 1), s) == "ninguno"


# ---------- Código de un solo uso (nivel fuerte) ----------

def test_el_titular_recibe_el_codigo_en_el_chat_y_desbloquea_el_saldo(conversacion, wa, db):
    gw = conversacion(MARIA)
    gw.contexto.contacto.ultimo_mensaje_entrante = T0  # está escribiendo ahora: la ventana de 24 h está abierta
    verificar(gw)
    assert gw.ejecutar("consultar_estado_cuenta").codigo == "verificacion_requerida"
    assert gw.ejecutar("solicitar_codigo").ok
    [(destino, _)] = wa.enviados
    assert destino == MARIA
    codigo = codigo_enviado(wa)
    assert codigo not in str(db.scalars(select(Verificacion)).one().__dict__)  # en la base solo queda un hash
    assert gw.ejecutar("confirmar_codigo", {"codigo": "000000"}).codigo == "codigo_incorrecto"
    assert gw.ejecutar("consultar_estado_cuenta").codigo == "verificacion_requerida"
    r = gw.ejecutar("confirmar_codigo", {"codigo": codigo})
    assert r.ok and r.datos["nivel"] == "fuerte"
    assert gw.ejecutar("consultar_estado_cuenta").datos["cliente_id"] == 1


def test_el_codigo_va_al_numero_registrado_no_al_del_tercero(conversacion, wa, db, tenant):
    tercero = conversacion(TERCERO)
    verificar(tercero, "1802345678", relacion="hijo")
    # El titular (María) no ha escrito en 24 h y el ISP no tiene plantilla: no se puede enviar, y NADA va al tercero
    assert tercero.ejecutar("solicitar_codigo").codigo == "codigo_sin_plantilla"
    assert wa.enviados == [] and wa.plantillas == []

    tenant.plantilla_codigo_verificacion = "codigo_verificacion"
    db.commit()
    assert tercero.ejecutar("solicitar_codigo").ok
    [(destino, plantilla, idioma, parametros)] = wa.plantillas
    assert (destino, plantilla, idioma) == (MARIA, "codigo_verificacion", "es") and re.fullmatch(r"\d{6}", parametros[0])
    assert wa.enviados == []  # al hijo no se le entrega el código: se lo tiene que dar el titular
    assert tercero.ejecutar("confirmar_codigo", {"codigo": parametros[0]}).ok


def test_el_codigo_se_envia_como_mensaje_normal_si_el_titular_escribio_hace_poco(conversacion, wa, db):
    tercero = conversacion(TERCERO)
    verificar(tercero, "1802345678")
    maria = conversacion(MARIA, conversacion="otra").contexto.contacto
    maria.ultimo_mensaje_entrante = T0 - timedelta(hours=3)
    db.commit()
    assert tercero.ejecutar("solicitar_codigo").ok
    assert [d for d, _ in wa.enviados] == [MARIA] and wa.plantillas == []


def test_el_codigo_expira_y_limita_los_intentos(conversacion, wa):
    gw = conversacion(MARIA)
    gw.contexto.contacto.ultimo_mensaje_entrante = T0
    verificar(gw)
    s = get_settings()

    gw.ejecutar("solicitar_codigo")
    gw.contexto.ahora = T0 + timedelta(minutes=s.verif_codigo_vigencia_min + 1)
    assert gw.ejecutar("confirmar_codigo", {"codigo": codigo_enviado(wa)}).codigo == "codigo_expirado"  # aunque sea el correcto
    assert gw.ejecutar("confirmar_codigo", {"codigo": codigo_enviado(wa)}).codigo == "codigo_sin_codigo"

    gw.ejecutar("solicitar_codigo")
    bueno = codigo_enviado(wa)
    malo = "000000" if bueno != "000000" else "111111"
    for _ in range(s.verif_codigo_max_intentos - 1):
        assert gw.ejecutar("confirmar_codigo", {"codigo": malo}).codigo == "codigo_incorrecto"
    assert gw.ejecutar("confirmar_codigo", {"codigo": malo}).codigo == "codigo_agotado"
    assert gw.ejecutar("confirmar_codigo", {"codigo": bueno}).codigo == "codigo_sin_codigo"  # ese código ya no sirve
    assert gw.contexto.nivel == "basica"


def test_no_se_pueden_pedir_codigos_en_rafaga(conversacion, wa):
    gw = conversacion(MARIA)
    gw.contexto.contacto.ultimo_mensaje_entrante = T0
    verificar(gw)
    assert gw.ejecutar("solicitar_codigo").ok
    assert gw.ejecutar("solicitar_codigo").codigo == "codigo_muy_pronto"
    assert len(wa.enviados) == 1  # al titular no se le llena el WhatsApp de códigos
    gw.contexto.ahora = T0 + timedelta(minutes=2)
    assert gw.ejecutar("solicitar_codigo").ok


def test_sin_cedula_verificada_no_se_puede_pedir_ni_confirmar_codigo(conversacion, wa):
    gw = conversacion(TERCERO)
    assert gw.ejecutar("solicitar_codigo").codigo == "verificacion_requerida"
    assert gw.ejecutar("confirmar_codigo", {"codigo": "123456"}).codigo == "verificacion_requerida"
    assert wa.enviados == [] and wa.plantillas == []


def test_el_fuerte_dura_poco_y_despues_vuelve_al_basico(conversacion, wa):
    gw = conversacion(MARIA)
    gw.contexto.contacto.ultimo_mensaje_entrante = T0
    verificar(gw)
    gw.ejecutar("solicitar_codigo")
    gw.ejecutar("confirmar_codigo", {"codigo": codigo_enviado(wa)})
    s = get_settings()
    v = gw.contexto.verificacion
    assert identidad.nivel_de(v, T0 + timedelta(minutes=s.verif_vigencia_fuerte_min - 1), s) == "fuerte"
    assert identidad.nivel_de(v, T0 + timedelta(minutes=s.verif_vigencia_fuerte_min + 1), s) == "basica"


# ---------- Auditoría ----------

def test_la_auditoria_registra_cliente_nivel_y_nunca_el_codigo(conversacion, wa, db):
    gw = conversacion(MARIA)
    gw.contexto.contacto.ultimo_mensaje_entrante = T0
    verificar(gw)
    gw.ejecutar("solicitar_codigo")
    codigo = codigo_enviado(wa)
    gw.ejecutar("confirmar_codigo", {"codigo": codigo})
    gw.ejecutar("consultar_estado_cuenta")
    filas = db.scalars(select(LlamadaHerramienta).order_by(LlamadaHerramienta.id)).all()
    assert [(f.herramienta, f.nivel, f.cliente_id) for f in filas] == [
        ("verificar_cedula", "basica", 1), ("solicitar_codigo", "basica", 1), ("confirmar_codigo", "fuerte", 1),
        ("consultar_estado_cuenta", "fuerte", 1)]
    assert codigo not in str([f.argumentos for f in filas]) and filas[2].argumentos == {"codigo": "***"}
    assert "1802345678" not in str([f.argumentos for f in filas])  # la cédula se enmascara como siempre


def test_el_ticket_lleva_quien_lo_reporto(conversacion, erp_mock):
    gw = conversacion(TERCERO, agente="soporte")
    verificar(gw, "1802345678", nombre_de_quien_escribe="Diego", relacion="hijo")
    t = gw.ejecutar("crear_ticket", {"categoria": "wifi", "resumen": "El wifi está lento en toda la casa de mi papá"})
    assert t.ok
    resumen = erp_mock.ver_ticket(t.datos["id"]).resumen
    assert "Reportado por WhatsApp 593987654300" in resumen and "dice ser: hijo (Diego)" in resumen
