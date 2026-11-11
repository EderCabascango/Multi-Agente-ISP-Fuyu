"""Tests contra un Postgres real (docker compose up -d): la restricción EXCLUDE solo existe en Postgres."""

import os
from datetime import time
from pathlib import Path

# Configuración de test ANTES de importar la app (get_settings se cachea).
TEST_DB = os.environ.get("TEST_DATABASE_URL", "postgresql+psycopg://fuyu:fuyu@localhost:5433/fuyu_test")
os.environ.update(
    ENTORNO="test",
    DATABASE_URL=TEST_DB,
    ADMIN_API_KEY="clave-admin-de-test",
    ICS_TOKEN="token-ics-de-test",
    TZ_NEGOCIO="America/Guayaquil",
    DURACION_CITA_MIN="30",
    ANTICIPACION_MIN_HORAS="3",
    MEET_BASE_URL="https://meet.jit.si",
    MEET_PREFIJO="fuyu",
    PAIS_TELEFONO="593",
    WHATSAPP_TOKEN="",
    WHATSAPP_PHONE_NUMBER_ID="123456789",
    WHATSAPP_APP_SECRET="secreto-de-test",
    WHATSAPP_VERIFY_TOKEN="verificar-de-test",
)

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.db import get_engine, get_sessionmaker  # noqa: E402
from app.main import app  # noqa: E402
from app.models import HorarioBase, Lead  # noqa: E402
from app.tiempo import local, obtener_ahora  # noqa: E402
from app.whatsapp.cliente import ClienteSimulado, get_cliente  # noqa: E402

RAIZ = Path(__file__).resolve().parents[1]

# "Hoy" en los tests: miércoles 11 de noviembre de 2026, 08:00 hora de Ecuador.
AHORA = local(2026, 11, 11, 8, 0)


class Reloj:
    def __init__(self):
        self.ahora = AHORA


@pytest.fixture(scope="session", autouse=True)
def base_de_datos():
    engine = get_engine()
    try:
        with engine.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
    except Exception as e:  # pragma: no cover
        pytest.exit(f"No se pudo conectar a la base de test ({TEST_DB}). ¿Corriste 'docker compose up -d'? {e}")
    cfg = Config(str(RAIZ / "alembic.ini"))
    cfg.attributes["database_url"] = TEST_DB
    cfg.attributes["configurar_logging"] = False
    command.upgrade(cfg, "head")
    yield
    engine.dispose()


@pytest.fixture(autouse=True)
def limpiar():
    yield
    with get_engine().begin() as conn:
        # DELETE en vez de TRUNCATE: con tablas pequeñas es mucho más rápido (sobre todo en Docker/Windows).
        for tabla in ("mensajes", "citas", "bloqueos", "leads", "horarios_base"):
            conn.execute(text(f"DELETE FROM {tabla}"))


@pytest.fixture
def db():
    s = get_sessionmaker()()
    yield s
    s.close()


@pytest.fixture
def reloj():
    r = Reloj()
    app.dependency_overrides[obtener_ahora] = lambda: r.ahora
    yield r
    app.dependency_overrides.pop(obtener_ahora, None)


@pytest.fixture
def client(reloj):
    with TestClient(app) as c:
        c.headers["X-API-Key"] = "clave-admin-de-test"
        yield c


@pytest.fixture
def cliente_wa():
    """Reemplaza el cliente de WhatsApp por uno que solo guarda lo enviado."""
    c = ClienteSimulado()
    app.dependency_overrides[get_cliente] = lambda: c
    yield c
    app.dependency_overrides.pop(get_cliente, None)


@pytest.fixture
def horario_semanal(db):
    """Lunes a viernes, 09:00–12:00 y 14:00–17:00."""
    for dia in range(5):
        db.add(HorarioBase(dia_semana=dia, hora_inicio=time(9), hora_fin=time(12)))
        db.add(HorarioBase(dia_semana=dia, hora_inicio=time(14), hora_fin=time(17)))
    db.commit()


@pytest.fixture
def lead(db):
    l = Lead(telefono="593991234567", nombre="María José", ciudad="Latacunga", rubro="Finca florícola",
             problema="Disponibilidad para los clientes")
    db.add(l)
    db.commit()
    return l
