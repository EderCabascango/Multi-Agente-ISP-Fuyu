"""Worker: procesa lo encolado, reintenta sin duplicar respuestas y manda lo imposible a muertos."""

import threading
import time

import pytest
from sqlalchemy import select

from fuyu.agentes.base import AgenteEco
from fuyu.canales.whatsapp.modelos import Mensaje
from fuyu.cola.worker import Worker
from tests.canales.whatsapp.test_webhook import enviar, payload, texto


class Falla:
    """Agente que falla las primeras `veces` veces y luego responde como el eco."""

    def __init__(self, veces: int):
        self.veces = veces
        self.llamadas = 0

    def responder(self, db, tenant, contacto, mensaje):
        self.llamadas += 1
        if self.llamadas <= self.veces:
            raise RuntimeError("fallo del agente")
        return AgenteEco().responder(db, tenant, contacto, mensaje)


@pytest.fixture
def trabajador(con_cola, cliente_wa):
    def crear(agente=None) -> Worker:
        return Worker(con_cola, agente or AgenteEco(), fabrica=lambda _t: cliente_wa, espera=0.01)

    return crear


def vaciar(w: Worker) -> int:
    return sum(1 for p in w.particiones for _ in iter(lambda: w.una_vuelta(p), False))


def entrantes(db) -> list[Mensaje]:
    db.expire_all()
    return list(db.scalars(select(Mensaje).where(Mensaje.direccion == "entrante").order_by(Mensaje.id)))


def test_el_worker_procesa_lo_que_encolo_el_webhook(client, trabajador, cliente_wa, db):
    enviar(client, payload(texto("Hola desde la cola")))
    assert cliente_wa.enviados == []
    assert vaciar(trabajador()) == 1
    assert cliente_wa.textos() == ["Eco: Hola desde la cola"]
    assert [m.procesado for m in entrantes(db)] == [True]


def test_los_mensajes_de_un_cliente_se_procesan_en_orden(client, trabajador, cliente_wa):
    enviar(client, payload(texto("uno", "w1"), texto("dos", "w2"), texto("tres", "w3")))
    vaciar(trabajador())
    assert cliente_wa.textos() == ["Eco: uno", "Eco: dos", "Eco: tres"]


def test_un_fallo_se_reintenta_y_el_cliente_recibe_una_sola_respuesta(client, trabajador, cliente_wa, con_cola, db):
    agente = Falla(veces=1)
    enviar(client, payload(texto("Hola", "w1")))
    w = trabajador(agente)
    assert vaciar(w) == 2  # el intento fallido y el reintento
    assert cliente_wa.textos() == ["Eco: Hola"]
    assert [m.procesado for m in entrantes(db)] == [True]
    assert con_cola.estado()["muertos"] == 0 and con_cola.estado()["en_proceso"] == 0


def test_el_reenvio_de_meta_de_un_mensaje_ya_respondido_no_responde_dos_veces(client, trabajador, cliente_wa):
    for _ in range(2):
        enviar(client, payload(texto("Hola", "w1")))
    vaciar(trabajador())
    assert cliente_wa.textos() == ["Eco: Hola"]


def test_un_mensaje_que_siempre_falla_termina_en_muertos(client, trabajador, cliente_wa, con_cola, db):
    enviar(client, payload(texto("Hola", "w1")))
    vaciar(trabajador(Falla(veces=99)))
    assert cliente_wa.enviados == []
    assert con_cola.estado() == {"particiones": 4, "pendientes": 0, "en_proceso": 0, "diferidos": 0, "muertos": 1}
    assert "fallo del agente" in con_cola.muertos()[0]["error"]


def test_un_mensaje_para_un_numero_sin_isp_se_descarta(client, trabajador, cliente_wa, con_cola):
    enviar(client, payload(texto("Hola", "w1"), phone_number_id="999999"))
    vaciar(trabajador())
    assert cliente_wa.enviados == [] and con_cola.estado()["pendientes"] == 0 and con_cola.estado()["muertos"] == 0


def test_un_worker_nuevo_retoma_lo_que_dejo_a_medias_otro(client, trabajador, cliente_wa, con_cola):
    enviar(client, payload(texto("Hola", "w1")))
    p = next(p for p in range(4) if con_cola.tomar(p))  # un worker lo tomó y murió
    assert con_cola.estado()["en_proceso"] == 1
    w = trabajador()
    w.cola.recuperar(p)
    vaciar(w)
    assert cliente_wa.textos() == ["Eco: Hola"]


def test_los_hilos_atienden_las_particiones_hasta_que_se_les_pide_parar(client, trabajador, cliente_wa, con_cola):
    enviar(client, payload(texto("Hola", "w1")))
    parar = threading.Event()
    hilo = threading.Thread(target=trabajador().correr, args=(parar,))
    hilo.start()
    try:
        limite = time.time() + 10
        while not cliente_wa.enviados and time.time() < limite:
            time.sleep(0.02)
    finally:
        parar.set()
        hilo.join(timeout=10)
    assert cliente_wa.textos() == ["Eco: Hola"] and not hilo.is_alive()


def test_un_cliente_que_falla_no_detiene_a_otro_en_la_misma_particion(client, con_cola, cliente_wa):
    """Con el worker real: el mensaje de A falla y B (en su misma partición) recibe su respuesta sin esperar."""
    class FallaA:
        def responder(self, db, tenant, contacto, mensaje):
            if mensaje.telefono == a:
                raise RuntimeError("A siempre falla")
            return AgenteEco().responder(db, tenant, contacto, mensaje)

    candidatos = [f"5939910{i:05d}" for i in range(200)]
    a = candidatos[0]
    b = next(t for t in candidatos[1:] if con_cola.particion_de(f"123456789:{t}") == con_cola.particion_de(f"123456789:{a}"))
    con_cola.retroceso = 3600  # el reintento de A queda lejos: no puede ser lo que desbloquea a B
    enviar(client, payload(texto("de A", "wa1", desde=a), texto("de B", "wb1", desde=b), texto("otro de A", "wa2", desde=a),
                           texto("otro de B", "wb2", desde=b)))
    vaciar(Worker(con_cola, FallaA(), fabrica=lambda _t: cliente_wa, espera=0.01))
    assert cliente_wa.textos() == ["Eco: de B", "Eco: otro de B"]  # B completo y en orden; nada de A se adelantó
    assert con_cola.estado()["diferidos"] == 2  # los dos mensajes de A esperan su reintento, en orden
