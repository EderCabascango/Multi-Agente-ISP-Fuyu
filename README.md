# Fuyu · Agente de ventas en WhatsApp

Agente que atiende prospectos de Fuyu por WhatsApp, los califica, agenda reuniones en un
calendario propio (no Google Calendar), pasa la conversación a Wladimir cuando hace falta y
envía recordatorios con el link de la reunión.

## Estado

| Fase | Contenido | Estado |
|---|---|---|
| 1 | Calendario propio (backend) | ✅ |
| 2 | Webhook de WhatsApp + modo simulación | ⏳ |
| 3 | Grafo de LangGraph (calificación) | ⏳ |
| 4 | Agendamiento | ⏳ |
| 5 | Traspaso a humano y avisos | ⏳ |
| 6 | Recordatorios | ⏳ |
| 7 | Panel web | ⏳ |
| 8 | Despliegue en Railway | ⏳ |

## Requisitos

- Python 3.11+
- Docker (para Postgres local)

## Arranque local

```powershell
docker compose up -d                       # Postgres en localhost:5433 (bases fuyu y fuyu_test)
python -m venv .venv
.\.venv\Scripts\pip install -e ".[dev]"
copy .env.example .env                     # y completa ADMIN_API_KEY e ICS_TOKEN
.\.venv\Scripts\alembic upgrade head
.\.venv\Scripts\uvicorn app.main:app --reload
```

Documentación interactiva: http://127.0.0.1:8000/docs (botón **Authorize** → tu `ADMIN_API_KEY`).

## Tests

```powershell
docker compose up -d
.\.venv\Scripts\python -m pytest
```

Los tests usan la base `fuyu_test` (se borra y recrea en cada corrida) y un reloj fijo:
miércoles 11 de noviembre de 2026, 08:00 hora de Ecuador.

## Calendario (Fase 1)

Las fechas se guardan en UTC y la API las devuelve en hora local (`America/Guayaquil`, `-05:00`).
Una fecha sin zona que envíes (`2026-11-13T10:00:00`) se interpreta como hora local.

Todos los endpoints, salvo `/health` y `/calendario.ics`, piden el header `X-API-Key`.

| Método | Ruta | Qué hace |
|---|---|---|
| GET | `/disponibilidad?desde=&hasta=` | Huecos libres. `desde`/`hasta` aceptan `YYYY-MM-DD` (`hasta` inclusive) o ISO 8601. Por defecto, los próximos 7 días. |
| GET | `/citas?desde=&hasta=&estado=` | Citas con el resumen del lead. |
| GET | `/citas/{id}` | Una cita. |
| POST | `/citas` | Crea una cita (`lead_id`, `inicio`, `modalidad`, `lugar`, `notas`, `duracion_min`, `forzar`). 409 si choca con otra; 422 si cae fuera del horario, en un bloqueo o sin la anticipación mínima. |
| PATCH | `/citas/{id}` | Reprogramar (`inicio`), cancelar o cambiar `estado`, `modalidad`, `lugar` o `notas`. |
| GET/POST/PATCH/DELETE | `/horarios-base` | Disponibilidad semanal (`dia_semana`: 0 = lunes … 6 = domingo). |
| GET/POST/PATCH/DELETE | `/bloqueos` | Horas o días no disponibles. |
| GET/POST | `/leads` | Listar y crear/completar leads (upsert por teléfono). |
| GET | `/calendario.ics?token=` | Feed iCal de solo lectura. |

Reglas:

- Los huecos se ofrecen en bloques de `DURACION_CITA_MIN` desde el inicio de cada franja (09:00, 09:30, …).
- `forzar: true` permite agendar fuera de horario o en un bloqueo (uso de admin), **nunca** solapar dos citas.
- La base de datos impide solapes con una restricción `EXCLUDE USING gist` sobre `tstzrange(inicio, fin)`
  para las citas no canceladas, aunque lleguen dos peticiones a la vez.
- Reprogramar reinicia los flags de recordatorio. Cancelar libera el horario.

### Suscribirte al calendario desde el celular

- **iPhone:** Ajustes → Calendario → Cuentas → Añadir cuenta → Otra → Añadir calendario suscrito →
  `https://<tu-dominio>/calendario.ics?token=<ICS_TOKEN>`
- **Android / Google Calendar:** en calendar.google.com → Otros calendarios → Desde URL (Google actualiza
  los feeds externos cada varias horas; para ver cambios al instante usa una app que lea iCal directo).

El link de cada reunión lo crea `app/calendario/reuniones.py` (Jitsi Meet por defecto). Para cambiar a
Zoom o Daily basta con otra clase que implemente `GeneradorLinks.generar()`.
