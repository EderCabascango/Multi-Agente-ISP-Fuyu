# Una sola imagen para la API, el worker de la cola y las tareas (cambia el comando).
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

# ffmpeg: convierte las notas de voz de WhatsApp (AMR, AAC, OGG) a WAV antes de transcribirlas
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# Dependencias y paquete (incluye el panel web estático)
COPY pyproject.toml ./
COPY fuyu ./fuyu
RUN pip install .

# Migraciones (las corre el servicio `migrar` antes de arrancar)
COPY alembic.ini ./
COPY migrations ./migrations

RUN useradd --create-home --uid 10001 app
USER app
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=4s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/ready', timeout=3).status == 200 else 1)"
CMD ["uvicorn", "fuyu.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
