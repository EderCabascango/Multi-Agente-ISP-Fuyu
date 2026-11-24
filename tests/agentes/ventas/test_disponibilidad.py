from datetime import time

from fuyu.agentes.ventas.calendario.servicio import calcular_huecos
from fuyu.agentes.ventas.modelos import Bloqueo, Cita, HorarioBase
from fuyu.nucleo.tiempo import a_local, local
from tests.conftest import AHORA, tenant_id

VIERNES = (local(2026, 11, 13), local(2026, 11, 14))  # viernes 13, día completo en hora local


def horas(huecos):
    return [a_local(i).strftime("%H:%M") for i, _ in huecos]


def test_dia_libre_completo(db, horario_semanal):
    h = calcular_huecos(db, tenant_id(), *VIERNES, ahora=AHORA)
    assert horas(h) == [
        "09:00", "09:30", "10:00", "10:30", "11:00", "11:30",
        "14:00", "14:30", "15:00", "15:30", "16:00", "16:30",
    ]
    assert all((f - i).total_seconds() == 1800 for i, f in h)


def test_fin_de_semana_sin_horario(db, horario_semanal):
    assert calcular_huecos(db, tenant_id(), local(2026, 11, 14), local(2026, 11, 16), ahora=AHORA) == []


def test_bloqueo_quita_huecos(db, horario_semanal):
    db.add(Bloqueo(tenant_id=tenant_id(), inicio=local(2026, 11, 13, 10), fin=local(2026, 11, 13, 11), motivo="Dentista"))
    db.commit()
    h = horas(calcular_huecos(db, tenant_id(), *VIERNES, ahora=AHORA))
    assert "10:00" not in h and "10:30" not in h
    assert "09:30" in h and "11:00" in h
    assert len(h) == 10


def test_bloqueo_parcial_quita_el_hueco_que_toca(db, horario_semanal):
    db.add(Bloqueo(tenant_id=tenant_id(), inicio=local(2026, 11, 13, 9, 45), fin=local(2026, 11, 13, 10, 15)))
    db.commit()
    h = horas(calcular_huecos(db, tenant_id(), *VIERNES, ahora=AHORA))
    assert "09:30" not in h and "10:00" not in h
    assert "09:00" in h and "10:30" in h


def test_bloqueo_de_dia_completo(db, horario_semanal):
    db.add(Bloqueo(tenant_id=tenant_id(), inicio=local(2026, 11, 13), fin=local(2026, 11, 14), motivo="Feria"))
    db.commit()
    assert calcular_huecos(db, tenant_id(), *VIERNES, ahora=AHORA) == []


def test_citas_activas_ocupan_y_canceladas_no(db, horario_semanal, lead):
    db.add(Cita(tenant_id=tenant_id(), lead_id=lead.id, inicio=local(2026, 11, 13, 9, 30), fin=local(2026, 11, 13, 10)))
    db.add(Cita(tenant_id=tenant_id(), lead_id=lead.id, inicio=local(2026, 11, 13, 15), fin=local(2026, 11, 13, 15, 30), estado="cancelada"))
    db.commit()
    h = horas(calcular_huecos(db, tenant_id(), *VIERNES, ahora=AHORA))
    assert "09:30" not in h
    assert "15:00" in h
    assert len(h) == 11


def test_anticipacion_minima(db, horario_semanal):
    # Ahora: miércoles 08:00. Con 3 h de anticipación, lo primero es 11:00.
    h = horas(calcular_huecos(db, tenant_id(), local(2026, 11, 11), local(2026, 11, 12), ahora=AHORA))
    assert h[0] == "11:00"
    assert h == ["11:00", "11:30", "14:00", "14:30", "15:00", "15:30", "16:00", "16:30"]


def test_franja_que_no_alcanza_para_una_cita(db):
    db.add(HorarioBase(tenant_id=tenant_id(), dia_semana=4, hora_inicio=time(9), hora_fin=time(9, 45)))
    db.commit()
    assert horas(calcular_huecos(db, tenant_id(), *VIERNES, ahora=AHORA)) == ["09:00"]


def test_api_disponibilidad_en_hora_local(client, horario_semanal):
    r = client.get("/disponibilidad", params={"desde": "2026-11-13", "hasta": "2026-11-13"})
    assert r.status_code == 200
    datos = r.json()
    assert len(datos) == 12
    assert datos[0] == {
        "inicio": "2026-11-13T09:00:00-05:00",
        "fin": "2026-11-13T09:30:00-05:00",
        "etiqueta": "viernes 13 de noviembre, 09:00",
    }


def test_api_disponibilidad_por_defecto_proximos_7_dias(client, horario_semanal):
    r = client.get("/disponibilidad")
    assert r.status_code == 200
    # mié (8 por anticipación) + jue + vie + lun + mar (12 c/u) = 56
    assert len(r.json()) == 8 + 12 * 4


def test_api_disponibilidad_requiere_api_key(client):
    r = client.get("/disponibilidad", headers={"X-API-Key": "mala"})
    assert r.status_code == 401


def test_api_rango_invalido(client):
    assert client.get("/disponibilidad", params={"desde": "2026-11-13", "hasta": "2026-11-12"}).status_code == 422
    assert client.get("/disponibilidad", params={"desde": "ayer"}).status_code == 422
