import secrets

from fastapi import HTTPException, Query, Security, status
from fastapi.security import APIKeyHeader

from fuyu.nucleo.config import get_settings

_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def requiere_admin(api_key: str | None = Security(_api_key_header)) -> None:
    esperado = get_settings().admin_api_key
    if not api_key or not secrets.compare_digest(api_key.encode(), esperado.encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "API key inválida o ausente")


def requiere_token_ics(token: str = Query(...)) -> None:
    esperado = get_settings().ics_token
    if not secrets.compare_digest(token.encode(), esperado.encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Token inválido")
