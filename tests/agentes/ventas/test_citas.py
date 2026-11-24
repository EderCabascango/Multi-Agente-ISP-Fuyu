import re
import threading
from datetime import datetime

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from fuyu.agentes.ventas.calendario import servicio
from fuyu.agentes.ventas.calendario.reuniones import JitsiGenerador
from fuyu.nucleo.db import get_sessionmaker
from fuyu.agentes.ventas.modelos import Cita
from fuyu.nucleo.tiempo import UTC, local
from tests.conftest import AHORA, nuevo_lead, tenant_id

LINK = re.compile(r"^https://meet\.jit\.si/fuyu-[a-z0-9]{12}$")


def crear(client, lead, inicio="2026-11-13T10:00:00", **extra):
    return client.post("/citas", json={"lead_id": lead.id, "inicio": inicio, **extra})


def test_crear_cita_virtual(client, horario_semanal, lead, db):
    r = crear(client, lead)
    assert r.status_code == 201, r.text
    c = r.json()
    assert c["inicio"] == "2026-11-13T10:00:00-05:00"
    assert c["fin"] == "2026-11-13T10:30:00-05:00"
    assert c["etiqueta"] == "viernes 13 de noviembre, 10:00"
    assert c["estado"] == "pendiente"
    assert LINK.match(c["link_reunion"])
    assert "maria" not in c["link_reunion"] and "jose" not in c["link_reunion"]  # sin datos del cliente
    assert c["lead"]["nombre"] == "María José"

    # En la base se guarda en UTC
    utc = db.execute(text("SELECT inicio AT TIME ZONE 'UTC' FROM citas")).scalar_one()
    assert utc == datetime(2026, 11, 13, 15, 0)
    db.refresh(lead)
    assert lead.etapa == "cita_agendada"


def test_links_son_unicos(client, horario_semanal, lead):
    a = crear(client, lead, "2026-11-13T10:00:00").json()["link_reunion"]
    b = crear(client, lead, "2026-11-13T11:00:00").json()["link_reunion"]
    assert a != b


def test_cita_presencial_sin_link_y_con_ciudad(client, horario_semanal, lead):
    c = crear(client, lead, modalidad="presencial").json()
    assert c["link_reunion"] is None
    assert c["lugar"] == "Latacunga"


def test_solape_exacto_da_409(client, horario_semanal, lead):
    assert crear(client, lead).status_code == 201
    r = crear(client, lead)
    assert r.status_code == 409


def test_solape_parcial_da_409_incluso_forzando(client, horario_semanal, lead):
    assert crear(client, lead, "2026-11-13T10:00:00").status_code == 201
    r = crear(client, lead, "2026-11-13T10:15:00", forzar=True)
    assert r.status_code == 409


def test_citas_contiguas_si_se_permiten(client, horario_semanal, lead):
    assert crear(client, lead, "2026-11-13T10:00:00").status_code == 201
    assert crear(client, lead, "2026-11-13T10:30:00").status_code == 201
    assert crear(client, lead, "2026-11-13T09:30:00").status_code == 201


def test_hora_con_zona_explicita(client, horario_semanal, lead):
    # 15:00 UTC = 10:00 en Ecuador
    r = crear(client, lead, "2026-11-13T15:00:00Z")
    assert r.json()["inicio"] == "2026-11-13T10:00:00-05:00"


@pytest.mark.parametrize(
    "inicio,motivo",
    [
        ("2026-11-14T10:00:00", "fuera"),        # sábado
        ("2026-11-13T12:00:00", "fuera"),        # después de la franja de la mañana
        ("2026-11-13T11:45:00", "fuera"),        # termina 12:15, se sale de la franja
        ("2026-11-11T10:00:00", "anticipación"),  # hoy dentro de las 3 h
        ("2026-11-10T10:00:00", "anticipación"),  # en el pasado
    ],
)
def test_fuera_de_horario_da_422(client, horario_semanal, lead, inicio, motivo):
    r = crear(client, lead, inicio)
    assert r.status_code == 422
    assert motivo in r.json()["detail"]


def test_en_bloqueo_da_422_y_forzar_lo_permite(client, horario_semanal, lead):
    client.post("/bloqueos", json={"inicio": "2026-11-13T10:00:00", "fin": "2026-11-13T11:00:00"})
    assert crear(client, lead).status_code == 422
    assert crear(client, lead, forzar=True).status_code == 201


def test_lead_inexistente_da_404(client, horario_semanal):
    r = client.post("/citas", json={"lead_id": 999, "inicio": "2026-11-13T10:00:00"})
    assert r.status_code == 404


def test_cancelar_libera_el_horario(client, horario_semanal, lead, db):
    cita = crear(client, lead).json()
    r = client.patch(f"/citas/{cita['id']}", json={"estado": "cancelada"})
    assert r.status_code == 200
    assert r.json()["estado"] == "cancelada"
    db.refresh(lead)
    assert lead.etapa == "calificado"

    huecos = client.get("/disponibilidad", params={"desde": "2026-11-13", "hasta": "2026-11-13"}).json()
    assert "2026-11-13T10:00:00-05:00" in [h["inicio"] for h in huecos]
    assert crear(client, lead).status_code == 201


def test_reactivar_cancelada_ocupada_da_409(client, horario_semanal, lead):
    cita = crear(client, lead).json()
    client.patch(f"/citas/{cita['id']}", json={"estado": "cancelada"})
    assert crear(client, lead).status_code == 201
    r = client.patch(f"/citas/{cita['id']}", json={"estado": "pendiente"})
    assert r.status_code == 409


def test_reprogramar(client, horario_semanal, lead, db):
    cita = crear(client, lead).json()
    db.execute(text("UPDATE citas SET recordatorio_24h_enviado = true, link_enviado = true"))
    db.commit()

    r = client.patch(f"/citas/{cita['id']}", json={"inicio": "2026-11-16T15:00:00"})
    assert r.status_code == 200, r.text
    c = r.json()
    assert c["inicio"] == "2026-11-16T15:00:00-05:00"
    assert c["fin"] == "2026-11-16T15:30:00-05:00"
    assert c["etiqueta"] == "lunes 16 de noviembre, 15:00"
    assert c["recordatorio_24h_enviado"] is False and c["link_enviado"] is False
    assert c["link_reunion"] == cita["link_reunion"]


def test_reprogramar_a_horario_ocupado_da_409(client, horario_semanal, lead):
    a = crear(client, lead, "2026-11-13T10:00:00").json()
    crear(client, lead, "2026-11-13T11:00:00")
    r = client.patch(f"/citas/{a['id']}", json={"inicio": "2026-11-13T11:00:00"})
    assert r.status_code == 409


def test_reprogramar_dentro_de_su_propio_horario(client, horario_semanal, lead):
    # Mover 10:00 -> 10:15 se solapa consigo misma; no debe contar como choque.
    a = crear(client, lead, "2026-11-13T10:00:00").json()
    r = client.patch(f"/citas/{a['id']}", json={"inicio": "2026-11-13T10:15:00"})
    assert r.status_code == 200


def test_cambiar_a_virtual_genera_link(client, horario_semanal, lead):
    c = crear(client, lead, modalidad="presencial").json()
    r = client.patch(f"/citas/{c['id']}", json={"modalidad": "virtual"}).json()
    assert LINK.match(r["link_reunion"])


def test_marcar_realizada(client, horario_semanal, lead):
    c = crear(client, lead).json()
    r = client.patch(f"/citas/{c['id']}", json={"estado": "realizada", "notas": "Interesada en el demo"})
    assert r.json()["estado"] == "realizada"
    assert r.json()["notas"] == "Interesada en el demo"


def test_listar_citas_por_rango(client, horario_semanal, lead):
    crear(client, lead, "2026-11-13T10:00:00")
    crear(client, lead, "2026-11-16T10:00:00")
    r = client.get("/citas", params={"desde": "2026-11-13", "hasta": "2026-11-13"})
    assert [c["inicio"] for c in r.json()] == ["2026-11-13T10:00:00-05:00"]
    assert len(client.get("/citas").json()) == 2


# ---------- Garantía de la base de datos ----------

def test_la_base_rechaza_solapes_aunque_se_salte_la_validacion(db, lead):
    db.add(Cita(tenant_id=tenant_id(), lead_id=lead.id, inicio=local(2026, 11, 13, 10), fin=local(2026, 11, 13, 10, 30)))
    db.commit()
    db.add(Cita(tenant_id=tenant_id(), lead_id=lead.id, inicio=local(2026, 11, 13, 10, 10), fin=local(2026, 11, 13, 10, 40)))
    with pytest.raises(IntegrityError, match="citas_sin_solape"):
        db.commit()
    db.rollback()
    # Una cancelada sí puede coincidir
    db.add(Cita(tenant_id=tenant_id(), lead_id=lead.id, inicio=local(2026, 11, 13, 10), fin=local(2026, 11, 13, 10, 30), estado="cancelada"))
    db.commit()


def test_peticiones_simultaneas_solo_una_gana(horario_semanal, db):
    leads = [nuevo_lead(db, f"59399000000{i}", f"Cliente {i}") for i in range(5)]
    ids = [l.id for l in leads]
    tid = tenant_id()

    barrera = threading.Barrier(len(ids))
    resultados: list[str] = []
    candado = threading.Lock()

    def intentar(lead_id):
        s = get_sessionmaker()()
        try:
            barrera.wait()
            servicio.crear_cita(
                s, tenant_id=tid, lead_id=lead_id, inicio=local(2026, 11, 13, 10), ahora=AHORA, generador=JitsiGenerador()
            )
            r = "ok"
        except servicio.ConflictoHorario:
            r = "409"
        finally:
            s.close()
        with candado:
            resultados.append(r)

    hilos = [threading.Thread(target=intentar, args=(i,)) for i in ids]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join(timeout=20)

    assert sorted(resultados) == ["409"] * 4 + ["ok"]
    assert db.execute(text("SELECT count(*) FROM citas")).scalar_one() == 1
