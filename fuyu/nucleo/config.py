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

    # LLM (OpenAI o Azure OpenAI). Con `azure_openai_endpoint` se usa Azure y los modelos son nombres de despliegue.
    openai_api_key: str = ""
    openai_base_url: str = ""
    erp_mock_telefono: str = ""  # solo dev: tu celular, para probar como la clienta 1 del ERP simulado
    azure_openai_endpoint: str = ""
    azure_openai_api_version: str = "2024-10-21"
    llm_modelo_pequeno: str = "gpt-4o-mini"  # router de intención
    llm_modelo_grande: str = "gpt-4o"  # subagentes (razonamiento y herramientas)
    llm_modelo_vision: str = ""  # si el modelo grande no ve imágenes: el que lee los comprobantes. Vacío = el grande.
    llm_modelo_respaldo: str = ""  # si el grande está saturado (429), se usa este de inmediato en vez de esperar
    llm_timeout_s: float = Field(default=30, gt=0)
    llm_max_pasos: int = Field(default=6, ge=1, le=20)  # vueltas de herramientas por mensaje
    llm_confianza_minima: float = Field(default=0.6, ge=0, le=1)  # por debajo, pasa a un humano
    historial_mensajes: int = Field(default=12, ge=1, le=50)

    llm_modelo_transcripcion: str = "whisper-1"  # notas de voz (en Azure, el nombre del despliegue)
    llm_modelo_embeddings: str = "text-embedding-3-small"  # 1536 dimensiones (fijas en el esquema de la base)
    # Proveedor de embeddings aparte (p. ej. Ollama local: http://localhost:11434/v1 con bge-m3). Vacío = el mismo del chat.
    # Un modelo con MENOS de 1536 dimensiones se rellena con ceros: el coseno no cambia y la base no necesita migración.
    embeddings_base_url: str = ""
    embeddings_api_key: str = ""
    conocimiento_umbral: float = Field(default=0.25, ge=0, le=1)  # similitud mínima para citar un pasaje
    conocimiento_max_bytes: int = Field(default=10_000_000, ge=1000)  # tamaño máximo de un documento
    audio_max_bytes: int = Field(default=2_000_000, ge=10_000)  # unos minutos de nota de voz; más largo se pide por texto

    # Cola de mensajes (Redis). Sin REDIS_URL el webhook procesa en el mismo proceso (solo desarrollo).
    redis_url: str = ""
    cola_particiones: int = Field(default=4, ge=1, le=64)  # un cliente siempre cae en la misma: sus mensajes van en orden
    cola_max_intentos: int = Field(default=3, ge=1, le=10)
    cola_retroceso_s: float = Field(default=2.0, ge=0)  # espera tras el 1.er fallo; se duplica en cada intento (máx. 5 min)

    # Cumplimiento de la Ley de Protección de Datos: aviso y consentimiento en el primer mensaje. Solo se apaga en tests.
    aviso_privacidad_activo: bool = True

    # Límites y retención
    limite_mensajes_por_minuto: int = Field(default=15, ge=1)  # por número de cliente: frena el spam y el gasto
    limite_mensajes_por_dia: int = Field(default=300, ge=1)
    retencion_mensajes_dias: int = Field(default=365, ge=30)  # se borran los mensajes más viejos
    retencion_argumentos_dias: int = Field(default=90, ge=7)  # se vacían los argumentos de la auditoría de herramientas

    # Verificación de identidad (el número de WhatsApp es el canal, no la identidad). Ajustables por entorno para los pilotos.
    verif_vigencia_basica_horas: int = Field(default=24, ge=1)  # cuánto dura haber dado la cédula
    verif_vigencia_fuerte_min: int = Field(default=60, ge=5)  # cuánto dura haber confirmado el código
    verif_codigo_vigencia_min: int = Field(default=5, ge=1, le=30)  # el código de un solo uso expira pronto
    verif_codigo_max_intentos: int = Field(default=3, ge=1, le=10)
    verif_max_fallos_cedula: int = Field(default=3, ge=1, le=10)  # cédulas erradas antes de bloquear el número
    verif_bloqueo_min: int = Field(default=30, ge=1)

    # Comprobantes de pago
    comprobante_antiguedad_max_dias: int = Field(default=30, ge=1)  # una fecha más vieja suma riesgo
    comprobante_retencion_dias: int = Field(default=30, ge=1)  # luego se borra la imagen (se conserva hash y datos)

    # Langfuse (trazas, costos por tenant). Sin claves, las trazas quedan desactivadas.
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"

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
            if not self.openai_api_key:
                faltan.append("openai_api_key")
            if not self.redis_url:
                faltan.append("redis_url")
            faltan += [n for n in ("langfuse_public_key", "langfuse_secret_key") if not getattr(self, n)]
            if faltan:
                raise ValueError(f"En prod faltan variables: {', '.join(f.upper() for f in faltan)}")
        return self

    @property
    def lista_agentes(self) -> list[str]:
        return [n.strip() for n in self.agentes_habilitados.split(",") if n.strip()]

    @property
    def llm_configurado(self) -> bool:
        return bool(self.openai_api_key)

    @property
    def langfuse_configurado(self) -> bool:
        return bool(self.langfuse_public_key and self.langfuse_secret_key)

    @property
    def es_dev(self) -> bool:
        return self.entorno in ("dev", "test")


@lru_cache
def get_settings() -> Settings:
    return Settings()
