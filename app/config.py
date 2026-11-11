"""Configuración leída de variables de entorno (o del archivo .env)."""

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    entorno: str = "dev"  # dev | test | prod
    database_url: str = "postgresql+psycopg://fuyu:fuyu@localhost:5433/fuyu"

    admin_api_key: str = Field(min_length=8)
    ics_token: str = Field(min_length=8)

    tz_negocio: str = "America/Guayaquil"
    duracion_cita_min: int = Field(default=30, ge=5, le=480)
    anticipacion_min_horas: float = Field(default=3, ge=0)

    meet_base_url: str = "https://meet.jit.si"
    meet_prefijo: str = "fuyu"

    @field_validator("database_url")
    @classmethod
    def _usar_psycopg(cls, v: str) -> str:
        # Railway entrega postgres:// o postgresql://; SQLAlchemy necesita el driver explícito.
        if v.startswith("postgres://"):
            v = "postgresql://" + v[len("postgres://"):]
        if v.startswith("postgresql://"):
            v = "postgresql+psycopg://" + v[len("postgresql://"):]
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()
