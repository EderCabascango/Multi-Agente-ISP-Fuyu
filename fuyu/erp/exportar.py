"""Genera docs/contrato-erp.openapi.json: el contrato que se entrega al equipo del ERP.

    python -m fuyu.erp.exportar
"""

import json
from pathlib import Path

from fuyu.erp.mock.app import crear_app_mock

DESTINO = Path(__file__).resolve().parents[2] / "docs" / "contrato-erp.openapi.json"


def contrato() -> dict:
    return crear_app_mock().openapi()


def texto() -> str:
    return json.dumps(contrato(), indent=2, ensure_ascii=False, sort_keys=True) + "\n"


if __name__ == "__main__":
    DESTINO.write_text(texto(), encoding="utf-8")
    print(f"Contrato escrito en {DESTINO}")
