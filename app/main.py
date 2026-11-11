import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import leads
from app.calendario import rutas as calendario
from app.calendario.servicio import ConflictoHorario, HorarioNoDisponible, NoEncontrado
from app.config import get_settings
from app.whatsapp import simulador, webhook

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="Fuyu · Agente de ventas", version="0.2.0")

    @app.exception_handler(ConflictoHorario)
    async def _conflicto(_: Request, e: ConflictoHorario):
        return JSONResponse(status_code=409, content={"detail": str(e)})

    @app.exception_handler(HorarioNoDisponible)
    async def _no_disponible(_: Request, e: HorarioNoDisponible):
        return JSONResponse(status_code=422, content={"detail": str(e)})

    @app.exception_handler(NoEncontrado)
    async def _no_encontrado(_: Request, e: NoEncontrado):
        return JSONResponse(status_code=404, content={"detail": str(e)})

    @app.get("/health", tags=["sistema"])
    def health():
        return {"status": "ok"}

    app.include_router(calendario.admin)
    app.include_router(calendario.publico)
    app.include_router(leads.router)
    app.include_router(webhook.router)
    if settings.es_dev:
        app.include_router(simulador.router)
    return app


app = create_app()
