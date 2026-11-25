"""Cola Redis: orden por cliente, confirmación, reintentos, recuperación tras una caída y mensajes muertos."""

import json
import threading

import pytest

from fuyu.cola import ColaRedis


def todas(cola: ColaRedis, p: int) -> list:
    out = []
    while (t := cola.tomar(p)):
        out.append(t)
        cola.confirmar(p, t[0])
    return out


def test_un_cliente_siempre_cae_en_la_misma_particion_y_en_orden(cola):
    ps = {cola.encolar("123:593982892471", {"n": i}) for i in range(5)}
    assert len(ps) == 1
    p = ps.pop()
    assert [t[1]["carga"]["n"] for t in todas(cola, p)] == [0, 1, 2, 3, 4]


def test_clientes_distintos_se_reparten_entre_particiones(cola):
    ps = {cola.encolar(f"123:5939{i:08d}", {}) for i in range(60)}
    assert ps == {0, 1, 2, 3}


def test_confirmar_saca_el_mensaje_de_en_proceso(cola):
    p = cola.encolar("c", {"x": 1})
    crudo, item = cola.tomar(p)
    assert cola.estado()["en_proceso"] == 1 and cola.estado()["pendientes"] == 0
    cola.confirmar(p, crudo)
    assert cola.estado() == {"particiones": 4, "pendientes": 0, "en_proceso": 0, "diferidos": 0, "muertos": 0}
    assert cola.tomar(p) is None


def test_un_fallo_se_difiere_y_se_reintenta_con_su_contador(cola):
    p = cola.encolar("c", {"n": 1})
    crudo, _ = cola.tomar(p)
    assert cola.fallar(p, crudo, "boom") is False
    assert cola.estado()["diferidos"] == 1 and cola.estado()["en_proceso"] == 0 and cola.estado()["pendientes"] == 0
    reintento = cola.tomar(p)[1]  # retroceso 0: vence enseguida y vuelve a salir
    assert reintento["carga"]["n"] == 1 and reintento["intentos"] == 1 and reintento["error"] == "boom"


def test_al_agotar_los_intentos_va_a_muertos(cola):
    p = cola.encolar("c", {"n": 1})
    for intento in range(3):
        crudo, _ = cola.tomar(p)
        muerto = cola.fallar(p, crudo, f"error {intento}")
    assert muerto is True
    assert cola.estado() | {"particiones": 4} == {"particiones": 4, "pendientes": 0, "en_proceso": 0, "diferidos": 0, "muertos": 1}
    [m] = cola.muertos()
    assert m["intentos"] == 3 and m["error"] == "error 2" and m["carga"] == {"n": 1}


def test_reencolar_muertos(cola):
    p = cola.encolar("c", {"mensaje": {"phone_number_id": "1", "telefono": "2"}})
    for _ in range(3):
        cola.fallar(p, cola.tomar(p)[0], "x")
    assert cola.reencolar_muertos(lambda carga: "c") == 1
    assert cola.estado()["muertos"] == 0
    assert cola.tomar(cola.particion_de("c"))[1]["intentos"] == 0


def test_recuperar_lo_que_dejo_a_medias_un_worker_caido(cola):
    p = cola.encolar("c", {"n": 1})
    cola.encolar("c", {"n": 2})
    cola.tomar(p)  # el worker lo tomó y murió sin confirmar
    assert cola.recuperar(p) == 1
    assert [t[1]["carga"]["n"] for t in todas(cola, p)] == [1, 2]  # vuelve al frente: el orden se conserva


def test_responde(cola, redis_falso):
    assert cola.responde() is True


# ---------- Webhook: encola en vez de procesar ----------

def test_el_webhook_solo_encola(client, con_cola, cliente_wa, db):
    from tests.canales.whatsapp.test_webhook import enviar, payload, texto

    r = enviar(client, payload(texto("Hola desde la cola")))
    assert r.status_code == 200
    assert con_cola.estado()["pendientes"] == 1
    assert cliente_wa.enviados == []  # nada se procesó todavía: eso es del worker
    [(_, item)] = [t for p in range(4) if (t := con_cola.tomar(p))]
    m = item["carga"]["mensaje"]
    assert m["texto"] == "Hola desde la cola" and m["crudo"]["type"] == "text" and m["phone_number_id"]


def test_si_redis_cae_el_webhook_responde_503_para_que_meta_reintente(client, cliente_wa):
    import redis

    from fuyu.cola import get_cola
    from fuyu.main import app
    from tests.canales.whatsapp.test_webhook import enviar, payload, texto

    class Caida:
        def encolar(self, *a, **k):
            raise redis.ConnectionError("sin Redis")

    app.dependency_overrides[get_cola] = lambda: Caida()
    try:
        assert enviar(client, payload(texto("Hola"))).status_code == 503
    finally:
        app.dependency_overrides.pop(get_cola, None)


def test_admin_ve_y_reencola_los_muertos(client_superadmin, con_cola):
    p = con_cola.encolar("1:2", {"mensaje": {"phone_number_id": "1", "telefono": "2"}})
    for _ in range(3):
        con_cola.fallar(p, con_cola.tomar(p)[0], "falló la base")
    r = client_superadmin.get("/admin/cola").json()
    assert r["muertos"] == 1 and r["ultimos_muertos"] == [{"intentos": 3, "error": "falló la base"}]
    assert client_superadmin.post("/admin/cola/muertos/reencolar").json() == {"reencolados": 1}
    assert client_superadmin.get("/admin/cola").json()["pendientes"] == 1


def test_admin_cola_sin_redis_configurado(client_superadmin):
    assert client_superadmin.get("/admin/cola").status_code == 503


# ---------- Sin bloqueo de cabecera ----------

class Reloj:
    def __init__(self):
        self.t = 1_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def lenta(redis_falso):
    """Cola con retroceso real (10 s, 20 s...) y reloj manual."""
    r = Reloj()
    return ColaRedis(redis_falso, particiones=4, max_intentos=3, retroceso=10, reloj=r), r


def dos_clientes_de_la_misma_particion(cola):
    for i in range(200):
        a, b = f"1:5939{i:08d}", f"1:5938{i:08d}"
        if cola.particion_de(a) == cola.particion_de(b) and a != b:
            return a, b
    raise AssertionError("no se encontraron dos clientes en la misma partición")


def procesar(cola, p, vistos):
    """Toma y confirma todo lo procesable ahora; devuelve lo procesado, en orden."""
    while (t := cola.tomar(p)):
        vistos.append(t[1]["carga"]["n"])
        cola.confirmar(p, t[0])
    return vistos


def test_un_cliente_que_falla_no_detiene_a_los_demas_de_su_particion(lenta):
    cola, reloj = lenta
    a, b = dos_clientes_de_la_misma_particion(cola)
    p = cola.encolar(a, {"n": "a1"})
    cola.encolar(b, {"n": "b1"})
    cola.encolar(a, {"n": "a2"})
    cola.encolar(b, {"n": "b2"})

    crudo, item = cola.tomar(p)
    assert item["carga"]["n"] == "a1"
    cola.fallar(p, crudo, "boom")  # a1 falla: el cliente A queda en espera 10 s

    assert procesar(cola, p, []) == ["b1", "b2"]  # B sigue fluyendo de inmediato; a2 se aparta detrás de a1
    assert cola.estado()["diferidos"] == 2 and cola.estado()["pendientes"] == 0

    reloj.t += 11  # vence el plazo: A retoma por a1 y luego a2, en su orden
    assert procesar(cola, p, []) == ["a1", "a2"]
    assert cola.estado() == {"particiones": 4, "pendientes": 0, "en_proceso": 0, "diferidos": 0, "muertos": 0}


def test_los_mensajes_que_llegan_mientras_el_cliente_espera_van_detras_de_los_suyos(lenta):
    cola, reloj = lenta
    a, _ = dos_clientes_de_la_misma_particion(cola)
    p = cola.encolar(a, {"n": 1})
    cola.fallar(p, cola.tomar(p)[0], "x")
    cola.encolar(a, {"n": 2})
    assert cola.tomar(p) is None  # n=2 se aparta, n=1 aún no vence
    cola.encolar(a, {"n": 3})
    reloj.t += 11
    assert procesar(cola, p, []) == [1, 2, 3]


def test_si_el_primero_vuelve_a_fallar_los_siguientes_siguen_esperando_detras(lenta):
    cola, reloj = lenta
    a, _ = dos_clientes_de_la_misma_particion(cola)
    p = cola.encolar(a, {"n": 1})
    cola.encolar(a, {"n": 2})
    cola.fallar(p, cola.tomar(p)[0], "x")  # 1 falla (vence en 10 s)
    assert cola.tomar(p) is None  # 2 se aparta
    reloj.t += 11
    crudo, item = cola.tomar(p)  # 1 vuelve...
    assert item["carga"]["n"] == 1 and item["intentos"] == 1
    cola.fallar(p, crudo, "otra vez")  # ...y falla otra vez: ahora espera 20 s
    reloj.t += 11  # 2 habría vencido con su plazo original, pero no puede adelantarse a 1
    assert cola.tomar(p) is None
    reloj.t += 10
    assert procesar(cola, p, []) == [1, 2]


def test_un_mensaje_muerto_no_frena_a_su_cliente_ni_a_los_demas(lenta):
    cola, reloj = lenta
    a, b = dos_clientes_de_la_misma_particion(cola)
    p = cola.encolar(a, {"n": "a1"})
    cola.encolar(a, {"n": "a2"})
    cola.encolar(b, {"n": "b1"})
    vistos = []
    for intento in range(3):
        crudo, item = cola.tomar(p)
        assert item["carga"]["n"] == "a1"  # a2 nunca se adelanta a a1 mientras a1 sigue vivo
        muerto = cola.fallar(p, crudo, f"error {intento}")
        procesar(cola, p, vistos)  # B sigue; a2 espera detrás de a1 hasta que a1 muera
        reloj.t += 100
    assert muerto is True and cola.estado()["muertos"] == 1
    assert procesar(cola, p, vistos) == ["b1", "a2"]  # B no esperó y A continúa con su siguiente mensaje
    assert cola.estado() | {"particiones": 4} == {"particiones": 4, "pendientes": 0, "en_proceso": 0, "diferidos": 0, "muertos": 1}


def test_el_retroceso_es_exponencial_y_tiene_tope(lenta):
    cola, reloj = lenta
    a, _ = dos_clientes_de_la_misma_particion(cola)
    cola.max_intentos = 99
    p = cola.encolar(a, {"n": 1})
    esperas = []
    for _ in range(7):
        crudo, _ = cola.tomar(p)
        inicio = reloj.t
        cola.fallar(p, crudo, "x")
        (_, vence), = cola._r.zrange(cola._diferidos(p), 0, -1, withscores=True)
        esperas.append(vence - inicio)
        reloj.t = vence + 0.01
    assert esperas == [10, 20, 40, 80, 160, 300, 300]


def test_un_mensaje_diferido_sobrevive_a_la_caida_del_worker(lenta):
    cola, reloj = lenta
    a, _ = dos_clientes_de_la_misma_particion(cola)
    p = cola.encolar(a, {"n": 1})
    cola.fallar(p, cola.tomar(p)[0], "x")
    nueva = ColaRedis(cola._r, particiones=4, retroceso=10, reloj=reloj)  # otro proceso, mismo Redis
    reloj.t += 11
    assert procesar(nueva, p, []) == [1]
