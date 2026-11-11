from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import leads
from app.calendario import rutas as calendario
from app.calendario.servicio import ConflictoHorario, HorarioNoDisponible, NoEncontrado


def create_app() -> FastAPI:
    app = FastAPI(title="Fuyu · Agente de ventas", version="0.1.0")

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
    return app


app = create_app()
