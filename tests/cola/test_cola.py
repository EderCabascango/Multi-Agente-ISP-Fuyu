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
    assert cola.estado() == {"particiones": 4, "pendientes": 0, "en_proceso": 0, "muertos": 0}
    assert cola.tomar(p) is None


def test_fallar_reencola_al_frente_para_no_romper_el_orden(cola):
    p = cola.encolar("c", {"n": 1})
    cola.encolar("c", {"n": 2})
    crudo, _ = cola.tomar(p)
    assert cola.fallar(p, crudo, "boom") is False
    primero = cola.tomar(p)[1]
    assert primero["carga"]["n"] == 1 and primero["intentos"] == 1 and primero["error"] == "boom"


def test_al_agotar_los_intentos_va_a_muertos(cola):
    p = cola.encolar("c", {"n": 1})
    for intento in range(3):
        crudo, _ = cola.tomar(p)
        muerto = cola.fallar(p, crudo, f"error {intento}")
    assert muerto is True
    assert cola.estado()["muertos"] == 1 and cola.estado()["pendientes"] == 0 and cola.estado()["en_proceso"] == 0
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
