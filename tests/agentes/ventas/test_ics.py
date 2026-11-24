from fuyu.agentes.ventas.calendario.ics import _plegar


def test_token_invalido(client):
    assert client.get("/calendario.ics", params={"token": "malo"}).status_code == 401
    assert client.get("/calendario.ics").status_code == 422


def test_feed_ics(client, horario_semanal, lead):
    a = client.post("/citas", json={"lead_id": lead.id, "inicio": "2026-11-13T10:00:00"}).json()
    b = client.post("/citas", json={"lead_id": lead.id, "inicio": "2026-11-13T11:00:00"}).json()
    client.patch(f"/citas/{b['id']}", json={"estado": "cancelada"})

    r = client.get("/calendario.ics", params={"token": "token-ics-de-test"}, headers={"X-API-Key": ""})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/calendar")
    cuerpo = r.text
    assert cuerpo.startswith("BEGIN:VCALENDAR\r\n")
    assert cuerpo.endswith("END:VCALENDAR\r\n")
    assert cuerpo.count("BEGIN:VEVENT") == 1  # la cancelada no aparece
    assert "DTSTART:20261113T150000Z" in cuerpo  # 10:00 Ecuador = 15:00 UTC
    assert "DTEND:20261113T153000Z" in cuerpo
    assert f"UID:cita-{a['id']}@fuyu" in cuerpo
    assert "SUMMARY:María José (Latacunga)" in cuerpo
    desplegado = cuerpo.replace("\r\n ", "")
    assert a["link_reunion"] in desplegado


def test_lineas_largas_se_pliegan_sin_romper_utf8():
    linea = "DESCRIPTION:" + "ñ" * 100
    partes = _plegar(linea)
    assert all(len(p.encode("utf-8")) <= 75 for p in partes)
    assert "".join(p[1:] if i else p for i, p in enumerate(partes)) == linea
