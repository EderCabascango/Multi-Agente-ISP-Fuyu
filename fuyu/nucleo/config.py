"""Configuración leída de variables de entorno (o del archivo .env)."""

from functools import lru_cache

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    entorno: str = "dev"  # dev | test | prod
    database_url: str = "postgresql+psycopg://fuyu:fuyu@localhost:5433/fuyu"

    # Módulos de agentes activos, separados por coma (ventas, y más adelante pagos, soporte, asistente).
    agentes_habilitados: str = "ventas"

    admin_api_key: str = Field(min_length=8)

    tz_negocio: str = "America/Guayaquil"
    pais_telefono: str = "593"
    duracion_cita_min: int = Field(default=30, ge=5, le=480)
    anticipacion_min_horas: float = Field(default=3, ge=0)

    meet_base_url: str = "https://meet.jit.si"
    meet_prefijo: str = "fuyu"

    # Clave Fernet para cifrar secretos de los tenants en la base (p. ej. el token de WhatsApp).
    #   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    clave_secretos: str = ""

    # WhatsApp Cloud API (Meta): lo que es de la app de Meta, común a todos los tenants.
    # El número (phone_number_id) y el token de cada ISP viven en su tenant.
    whatsapp_app_secret: str = ""
    whatsapp_verify_token: str = ""
    whatsapp_api_version: str = "v23.0"

    @field_validator("database_url")
    @classmethod
    def _usar_psycopg(cls, v: str) -> str:
        # Railway entrega postgres:// o postgresql://; SQLAlchemy necesita el driver explícito.
        if v.startswith("postgres://"):
            v = "postgresql://" + v[len("postgres://"):]
        if v.startswith("postgresql://"):
            v = "postgresql+psycopg://" + v[len("postgresql://"):]
        return v

    @model_validator(mode="after")
    def _secretos_en_prod(self):
        if self.entorno == "prod":
            faltan = [
                n for n in ("whatsapp_app_secret", "whatsapp_verify_token", "clave_secretos")
                if not getattr(self, n)
            ]
            if faltan:
                raise ValueError(f"En prod faltan variables: {', '.join(f.upper() for f in faltan)}")
        return self

    @property
    def lista_agentes(self) -> list[str]:
        return [n.strip() for n in self.agentes_habilitados.split(",") if n.strip()]

    @property
    def es_dev(self) -> bool:
        return self.entorno in ("dev", "test")


@lru_cache
def get_settings() -> Settings:
    return Settings()
