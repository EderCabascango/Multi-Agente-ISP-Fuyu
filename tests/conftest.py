"""Tests contra un Postgres real (docker compose up -d): la restricción EXCLUDE solo existe en Postgres."""

import os
from datetime import time
from pathlib import Path

# Configuración de test ANTES de importar la app (get_settings se cachea).
TEST_DB = os.environ.get("TEST_DATABASE_URL", "postgresql+psycopg://fuyu:fuyu@localhost:5433/fuyu_test")
CLAVE_SECRETOS = "_JBJflQERs71wpJUtdqDO6ixmktOH9g4S0fIMz-xm_k="  # solo para tests
CLAVE_FUYU = "fk_clave-del-tenant-fuyu-de-test"
CLAVE_SUPERADMIN = "clave-superadmin-de-test"
WHATSAPP_NUMERO_FUYU = "123456789"
TOKEN_ICS_FUYU = "token-ics-de-test"

os.environ.update(
    ENTORNO="test",
    AVISO_PRIVACIDAD_ACTIVO="false",  # los tests de privacidad lo activan; el resto verifica el contenido de las respuestas
    DATABASE_URL=TEST_DB,
    ADMIN_API_KEY="clave-superadmin-de-test",
    AGENTES_HABILITADOS="ventas,asistente",
    CLAVE_SECRETOS=CLAVE_SECRETOS,
    TZ_NEGOCIO="America/Guayaquil",
    DURACION_CITA_MIN="30",
    ANTICIPACION_MIN_HORAS="3",
    MEET_BASE_URL="https://meet.jit.si",
    MEET_PREFIJO="fuyu",
    PAIS_TELEFONO="593",
    WHATSAPP_APP_SECRET="secreto-de-test",
    WHATSAPP_VERIFY_TOKEN="verificar-de-test",
)

from fuyu.nucleo.config import Settings  # noqa: E402

Settings.model_config["env_file"] = None  # los tests no leen el .env del desarrollador (claves y proveedores reales)

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from fuyu.agentes.ventas.leads import obtener_o_crear_lead  # noqa: E402
from fuyu.agentes.ventas.modelos import HorarioBase  # noqa: E402
from fuyu.canales.whatsapp.cliente import ClienteSimulado, get_fabrica_clientes  # noqa: E402
from fuyu.agentes.asistente import modelos as _modelos_asistente  # noqa: E402,F401
from fuyu.agentes.pagos import modelos as _modelos_pagos  # noqa: E402,F401
from fuyu.conocimiento import modelos as _modelos_conocimiento  # noqa: E402,F401
from fuyu.erp import modelos as _modelos_erp  # noqa: E402,F401
from fuyu.orquestador import modelos as _modelos_orquestador  # noqa: E402,F401
from fuyu.gateway import modelos as _modelos_gateway  # noqa: E402,F401
from fuyu.identidad import modelos as _modelos_identidad  # noqa: E402,F401
from fuyu.main import app  # noqa: E402
from fuyu.nucleo.db import get_engine, get_sessionmaker  # noqa: E402
from fuyu.nucleo.modelos import ClaveApi, Tenant  # noqa: E402
from fuyu.nucleo.seguridad import hash_clave  # noqa: E402
from fuyu.nucleo.tiempo import local, obtener_ahora  # noqa: E402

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

    # El tenant 'fuyu' lo crea la migración 0003; aquí se le dan credenciales conocidas.
    with get_sessionmaker()() as s:
        fuyu = s.query(Tenant).filter_by(slug="fuyu").one()
        fuyu.ics_token = TOKEN_ICS_FUYU
        fuyu.whatsapp_phone_number_id = WHATSAPP_NUMERO_FUYU
        s.add(ClaveApi(tenant_id=fuyu.id, nombre="tests", prefijo=CLAVE_FUYU[:10], hash=hash_clave(CLAVE_FUYU)))
        s.commit()
        TENANT["id"] = fuyu.id
    yield
    engine.dispose()


TENANT = {"id": 0}  # id del tenant 'fuyu' (lo fija base_de_datos)


def tenant_id() -> int:
    return TENANT["id"]


@pytest.fixture(autouse=True)
def sin_ffmpeg_por_defecto(monkeypatch):
    """Los tests de voz no dependen de que la máquina tenga ffmpeg; los de normalización lo simulan o lo exigen."""
    monkeypatch.setattr("fuyu.orquestador.audio._which", lambda _nombre: None)


@pytest.fixture(autouse=True)
def limpiar():
    yield
    with get_engine().begin() as conn:
        # DELETE en vez de TRUNCATE: con tablas pequeñas es mucho más rápido (sobre todo en Docker/Windows).
        for tabla in ("uso_llm", "asistente_turnos", "fragmentos", "documentos", "eventos_erp", "comprobantes", "llamadas_herramienta", "mensajes", "citas", "bloqueos", "leads", "contactos", "horarios_base"):
            conn.execute(text(f"DELETE FROM {tabla}"))
        # Los tenants que crean los tests desaparecen (en cascada); 'fuyu' vuelve a su estado base.
        conn.execute(text("DELETE FROM tenants WHERE slug <> 'fuyu'"))
        conn.execute(text("DELETE FROM claves_api WHERE hash <> :h"), {"h": hash_clave(CLAVE_FUYU)})
        conn.execute(text("UPDATE claves_api SET revocada = NULL"))
        conn.execute(
            text("UPDATE tenants SET activo = true, agentes = '{ventas}', nombre = 'Fuyu', ics_token = :ics, zona_horaria = 'America/Guayaquil', pais = 'EC', "
                 "whatsapp_phone_number_id = :wa, whatsapp_token_cifrado = NULL, cuentas_pago = '[]'::jsonb, erp_webhook_secreto_cifrado = NULL, limite_tokens_mes = NULL, plantilla_pago_aprobado = NULL, plantilla_pago_rechazado = NULL, plantilla_idioma = 'es', politica_privacidad_url = NULL, traspaso_webhook_url = NULL WHERE slug = 'fuyu'"),
            {"ics": TOKEN_ICS_FUYU, "wa": WHATSAPP_NUMERO_FUYU},
        )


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
    """Cliente autenticado como el ISP 'fuyu'."""
    with TestClient(app) as c:
        c.headers["X-API-Key"] = CLAVE_FUYU
        yield c


@pytest.fixture
def client_superadmin(reloj):
    """Cliente con la clave de superadmin de la plataforma (solo /admin/*)."""
    with TestClient(app) as c:
        c.headers["X-API-Key"] = CLAVE_SUPERADMIN
        yield c


@pytest.fixture
def cliente_wa():
    """Reemplaza el cliente de WhatsApp de todos los tenants por uno que solo guarda lo enviado."""
    c = ClienteSimulado()
    app.dependency_overrides[get_fabrica_clientes] = lambda: (lambda tenant: c)
    yield c
    app.dependency_overrides.pop(get_fabrica_clientes, None)


@pytest.fixture
def horario_semanal(db):
    """Lunes a viernes, 09:00–12:00 y 14:00–17:00."""
    for dia in range(5):
        db.add(HorarioBase(tenant_id=tenant_id(), dia_semana=dia, hora_inicio=time(9), hora_fin=time(12)))
        db.add(HorarioBase(tenant_id=tenant_id(), dia_semana=dia, hora_inicio=time(14), hora_fin=time(17)))
    db.commit()


def nuevo_lead(db, telefono="593991234567", nombre="María José", tenant=None, **campos):
    """Crea un lead (y su contacto) para el tenant 'fuyu' o el indicado."""
    lead = obtener_o_crear_lead(db, tenant if tenant is not None else tenant_id(), telefono)
    lead.contacto.nombre = nombre
    for k, v in campos.items():
        setattr(lead, k, v)
    db.commit()
    return lead


@pytest.fixture
def lead(db):
    return nuevo_lead(db, ciudad="Latacunga", rubro="Finca florícola", problema="Disponibilidad para los clientes")
