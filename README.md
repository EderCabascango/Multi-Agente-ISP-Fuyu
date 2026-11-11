# Fuyu · Agente de ventas en WhatsApp

Agente que atiende prospectos de Fuyu por WhatsApp, los califica, agenda reuniones en un
calendario propio (no Google Calendar), pasa la conversación a Wladimir cuando hace falta y
envía recordatorios con el link de la reunión.

## Estado

| Fase | Contenido | Estado |
|---|---|---|
| 1 | Calendario propio (backend) | ✅ |
| 2 | Webhook de WhatsApp + modo simulación | ✅ |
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
| GET/POST | `/leads?etapa=&telefono=` | Listar, buscar y crear/completar leads (upsert por teléfono). |
| GET | `/calendario.ics?token=` | Feed iCal de solo lectura. |

Reglas:

- Los huecos se ofrecen en bloques de `DURACION_CITA_MIN` desde el inicio de cada franja (09:00, 09:30, …).
- `forzar: true` permite agendar fuera de horario o en un bloqueo (uso de admin), **nunca** solapar dos citas.
- La base de datos impide solapes con una restricción `EXCLUDE USING gist` sobre `tstzrange(inicio, fin)`
  para las citas no canceladas, aunque lleguen dos peticiones a la vez.
- Reprogramar reinicia los flags de recordatorio. Cancelar libera el horario.
- `forzar` solo existe en la API de admin. El agente usa `crear_cita` / `actualizar_cita`, que siempre
  validan; `tests/test_forzar_solo_admin.py` falla si otro módulo intenta usar el flag.
- Los teléfonos se guardan como los manda WhatsApp (`593982892471`). Se aceptan `0982892471`,
  `+593 98 289 2471`, `098-289-2471`, etc.

### Suscribirte al calendario desde el celular

- **iPhone:** Ajustes → Calendario → Cuentas → Añadir cuenta → Otra → Añadir calendario suscrito →
  `https://<tu-dominio>/calendario.ics?token=<ICS_TOKEN>`
- **Android / Google Calendar:** en calendar.google.com → Otros calendarios → Desde URL (Google actualiza
  los feeds externos cada varias horas; para ver cambios al instante usa una app que lea iCal directo).

El link de cada reunión lo crea `app/calendario/reuniones.py`: `https://meet.jit.si/fuyu-<12 caracteres>`,
sin datos del cliente. Para cambiar a Zoom o Daily basta con otra clase que implemente `GeneradorLinks.generar()`.

## WhatsApp (Fase 2)

| Método | Ruta | Qué hace |
|---|---|---|
| GET | `/webhook` | Verificación de Meta (`hub.mode`, `hub.verify_token`, `hub.challenge`). |
| POST | `/webhook` | Valida `X-Hub-Signature-256` con `WHATSAPP_APP_SECRET`, responde 200 y procesa en background. |
| POST | `/simular` | Solo con `ENTORNO=dev`/`test` (pide `X-API-Key`). `{telefono, texto}` → lo que respondería el bot. |

Circuito de cada mensaje (`app/whatsapp/procesador.py`), igual para el webhook y para `/simular`:

1. Crea o carga el lead por teléfono normalizado.
2. Guarda el mensaje en `mensajes`. Si su `message_id` ya existía (Meta reenvía), lo ignora.
3. Actualiza `leads.ultimo_mensaje_entrante` (para la ventana de 24 h de la Fase 6).
4. Le pide la respuesta al bot y la envía; cada envío (o su error) queda en `mensajes`.

Los mensajes de un mismo número se procesan uno a la vez, en orden.

El cliente (`app/whatsapp/cliente.py`) envía texto, botones (máx. 3), listas (máx. 10 filas) y plantillas,
valida los límites de Meta antes de enviar y reintenta ante errores 429/5xx. Sin `WHATSAPP_TOKEN`, lo
que se enviaría se escribe en el log.

Por ahora el bot es un eco. Para probar los mensajes interactivos escribe `botones` o `lista`.
Para simular que el cliente tocó un botón: `{"telefono": "0982892471", "respuesta_id": "op_1", "texto": "Opción 1"}`.
