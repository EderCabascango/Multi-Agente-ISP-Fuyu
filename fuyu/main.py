import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from fuyu import __version__
from fuyu.admin import rutas as admin
from fuyu.agentes import cargar
from fuyu.canales.whatsapp import simulador, webhook
from fuyu.conocimiento import rutas as conocimiento
from fuyu.erp import eventos as eventos_erp
from fuyu.erp.mock.app import crear_app_mock
from fuyu.nucleo.config import get_settings
from fuyu.orquestador import rutas as conversaciones, trazas

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")


@asynccontextmanager
async def _ciclo_de_vida(_: FastAPI):
    yield
    trazas.vaciar()  # envía a Langfuse lo que quede pendiente


def create_app() -> FastAPI:
    """Ensambla la plataforma: núcleo + canales + los módulos de agentes habilitados."""
    settings = get_settings()
    app = FastAPI(title="Fuyu · Agentes de IA para ERP", version=__version__, lifespan=_ciclo_de_vida)

    @app.get("/health", tags=["sistema"])
    def health():
        return {"status": "ok", "version": __version__, "agentes": settings.lista_agentes}

    app.include_router(admin.router)
    app.include_router(webhook.router)
    app.include_router(conversaciones.router)
    app.include_router(eventos_erp.router)
    app.include_router(conocimiento.router)
    if settings.es_dev:
        app.include_router(simulador.router)
        # ERP de mentira para desarrollar los agentes sin el ERP real (url: http://127.0.0.1:8000/erp-mock)
        app.mount("/erp-mock", crear_app_mock())

    for modulo in cargar(settings.lista_agentes):
        for router in modulo.routers:
            app.include_router(router)
        for excepcion, codigo in modulo.errores_http.items():
            app.add_exception_handler(excepcion, _manejador(codigo))
    return app


def _manejador(codigo: int):
    async def manejar(_: Request, e: Exception):
        return JSONResponse(status_code=codigo, content={"detail": str(e)})

    return manejar


app = create_app()
