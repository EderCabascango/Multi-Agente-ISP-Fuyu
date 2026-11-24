"""`forzar` (saltarse horario, bloqueos y anticipación) es exclusivo de la API de admin.

Las tools del agente (Fases 3-4) usan crear_cita / actualizar_cita, que siempre validan.
"""

import inspect
import re
from pathlib import Path

import pytest

from fuyu.agentes.ventas.calendario import servicio
from fuyu.agentes.ventas.calendario.reuniones import JitsiGenerador
from fuyu.nucleo.tiempo import local
from tests.conftest import AHORA, tenant_id

RAIZ = Path(__file__).resolve().parents[3]
PAQUETE = RAIZ / "fuyu"
VENTAS = PAQUETE / "agentes" / "ventas"
# Únicos archivos autorizados a usar las variantes de admin o el flag.
AUTORIZADOS = {VENTAS / "calendario" / "servicio.py", VENTAS / "calendario" / "rutas.py", VENTAS / "schemas.py"}
PROHIBIDO = re.compile(r"\bforzar\b|validar_horario|_crear_cita\b|_actualizar_cita\b|crear_cita_admin|actualizar_cita_admin")


@pytest.mark.parametrize("funcion", [servicio.crear_cita, servicio.actualizar_cita])
def test_funciones_del_agente_no_aceptan_forzar(funcion):
    parametros = inspect.signature(funcion).parameters
    assert "forzar" not in parametros
    assert "validar_horario" not in parametros
    assert "duracion_min" not in parametros


def test_pasar_forzar_al_servicio_del_agente_falla(db, lead):
    with pytest.raises(TypeError):
        servicio.crear_cita(db, tenant_id=tenant_id(), lead_id=lead.id, inicio=local(2026, 11, 14, 10), ahora=AHORA,
                            generador=JitsiGenerador(), forzar=True)


def test_servicio_del_agente_siempre_valida(db, lead, horario_semanal):
    with pytest.raises(servicio.HorarioNoDisponible):  # sábado
        servicio.crear_cita(db, tenant_id=tenant_id(), lead_id=lead.id, inicio=local(2026, 11, 14, 10), ahora=AHORA,
                            generador=JitsiGenerador())
    cita = servicio.crear_cita(db, tenant_id=tenant_id(), lead_id=lead.id, inicio=local(2026, 11, 13, 10), ahora=AHORA,
                               generador=JitsiGenerador())
    with pytest.raises(servicio.HorarioNoDisponible):  # reprogramar a sábado
        servicio.actualizar_cita(db, tenant_id(), cita.id, ahora=AHORA, generador=JitsiGenerador(),
                                 inicio=local(2026, 11, 14, 10))


def test_ningun_otro_modulo_usa_forzar():
    """Barrera para el futuro: si el agente (otro agente, el canal de WhatsApp...) llegara a usar
    las variantes de admin o el flag, este test falla."""
    infractores = []
    for archivo in PAQUETE.rglob("*.py"):
        if archivo in AUTORIZADOS:
            continue
        for n, linea in enumerate(archivo.read_text(encoding="utf-8").splitlines(), 1):
            if PROHIBIDO.search(linea):
                infractores.append(f"{archivo.relative_to(RAIZ)}:{n}: {linea.strip()}")
    assert not infractores, "Uso no autorizado de forzar:\n" + "\n".join(infractores)


def test_forzar_solo_en_rutas_de_admin():
    """Toda ruta que acepte `forzar` debe exigir la API key de admin."""
    from fuyu.main import app

    esquema = app.openapi()
    modelos = esquema["components"]["schemas"]
    con_forzar = []
    for ruta, metodos in esquema["paths"].items():
        for metodo, op in metodos.items():
            ref = (op.get("requestBody", {}).get("content", {}).get("application/json", {})
                   .get("schema", {}).get("$ref", ""))
            modelo = modelos.get(ref.rsplit("/", 1)[-1], {})
            if "forzar" in modelo.get("properties", {}):
                con_forzar.append(f"{metodo} {ruta}")
                assert {"APIKeyHeader": []} in op.get("security", []), f"{metodo} {ruta} sin API key"
    assert sorted(con_forzar) == ["patch /citas/{cita_id}", "post /citas"]
