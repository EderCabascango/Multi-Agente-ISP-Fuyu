def test_crud_horarios_base(client):
    r = client.post("/horarios-base", json={"dia_semana": 0, "hora_inicio": "09:00", "hora_fin": "12:00"})
    assert r.status_code == 201
    h = r.json()
    assert h["dia_nombre"] == "lunes"

    r = client.patch(f"/horarios-base/{h['id']}", json={"hora_fin": "13:00"})
    assert r.json()["hora_fin"] == "13:00:00"

    assert len(client.get("/horarios-base").json()) == 1
    assert client.delete(f"/horarios-base/{h['id']}").status_code == 204
    assert client.get("/horarios-base").json() == []


def test_horario_invalido(client):
    assert client.post("/horarios-base", json={"dia_semana": 0, "hora_inicio": "12:00", "hora_fin": "09:00"}).status_code == 422
    assert client.post("/horarios-base", json={"dia_semana": 7, "hora_inicio": "09:00", "hora_fin": "12:00"}).status_code == 422
    h = client.post("/horarios-base", json={"dia_semana": 0, "hora_inicio": "09:00", "hora_fin": "12:00"}).json()
    assert client.patch(f"/horarios-base/{h['id']}", json={"hora_fin": "08:00"}).status_code == 422


def test_crud_bloqueos_en_hora_local(client):
    r = client.post("/bloqueos", json={"inicio": "2026-11-20T08:00:00", "fin": "2026-11-20T13:00:00", "motivo": "Viaje a Quito"})
    assert r.status_code == 201
    b = r.json()
    assert b["inicio"] == "2026-11-20T08:00:00-05:00"

    r = client.patch(f"/bloqueos/{b['id']}", json={"fin": "2026-11-20T18:00:00"})
    assert r.json()["fin"] == "2026-11-20T18:00:00-05:00"

    assert len(client.get("/bloqueos").json()) == 1
    assert client.get("/bloqueos", params={"desde": "2026-12-01", "hasta": "2026-12-05"}).json() == []

    assert client.delete(f"/bloqueos/{b['id']}").status_code == 204
    assert client.delete(f"/bloqueos/{b['id']}").status_code == 404


def test_bloqueo_invalido(client):
    r = client.post("/bloqueos", json={"inicio": "2026-11-20T13:00:00", "fin": "2026-11-20T08:00:00"})
    assert r.status_code == 422


def test_leads_upsert(client):
    r = client.post("/leads", json={"telefono": "593991112233", "nombre": "Carlos"})
    assert r.status_code == 201
    r = client.post("/leads", json={"telefono": "593991112233", "ciudad": "Ambato"})
    l = r.json()
    assert (l["nombre"], l["ciudad"], l["etapa"], l["modo"]) == ("Carlos", "Ambato", "nuevo", "bot")
    assert len(client.get("/leads").json()) == 1


def test_endpoints_admin_protegidos(client):
    for metodo, ruta in [("get", "/citas"), ("post", "/citas"), ("get", "/bloqueos"), ("get", "/horarios-base"), ("get", "/leads")]:
        r = getattr(client, metodo)(ruta, headers={"X-API-Key": ""})
        assert r.status_code == 401, ruta


def test_health(client):
    assert client.get("/health", headers={"X-API-Key": ""}).json() == {"status": "ok"}
