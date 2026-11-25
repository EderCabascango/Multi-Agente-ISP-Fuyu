"""Panel web del ISP: resumen de métricas, conversaciones que esperan a una persona y documentos de conocimiento.

Es una página estática: la clave de API del ISP la escribe la persona y vive solo en la pestaña del navegador
(sessionStorage); todas las llamadas van a la API de esta misma plataforma.
"""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse

DIR = Path(__file__).parent / "panel_web"
router = APIRouter(tags=["panel"], include_in_schema=False)

# Sin recursos externos y sin scripts en línea: si alguien inyectara texto en la página, no podría ejecutarlo.
CABECERAS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                               "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


@router.get("/panel")
def pagina():
    return FileResponse(DIR / "index.html", media_type="text/html; charset=utf-8", headers=CABECERAS)


@router.get("/panel/panel.js")
def script():
    return FileResponse(DIR / "panel.js", media_type="text/javascript; charset=utf-8", headers=CABECERAS)


@router.get("/panel/panel.css")
def estilos():
    return FileResponse(DIR / "panel.css", media_type="text/css; charset=utf-8", headers=CABECERAS)
