# Fuyu · Agentes de IA para ERP

Plataforma de agentes de IA que se integran al ERP de un ISP como módulos independientes. Cada ISP
(tenant) habilita los que contrate. Diseño completo en [docs/ARQUITECTURA.md](docs/ARQUITECTURA.md) y
en el documento técnico [docs/Fuyu_Arquitectura_Agentes_IA_ERP_ISP.pdf](docs/Fuyu_Arquitectura_Agentes_IA_ERP_ISP.pdf).

| Módulo | Agente | Canal | Estado |
|---|---|---|---|
| `agentes/asistente` | A1 · Asistente interno (RAG + datos del ERP) | Chat en el ERP | ✅ P8 |
| `agentes/pagos` | A2 · Validación de pagos | WhatsApp | ✅ P4 |
| `agentes/soporte` | A2 · Soporte técnico N1 | WhatsApp | ✅ P7 |
| `agentes/ventas` | A3 · Ventas de ISP (y agenda comercial del tenant Fuyu) | WhatsApp | ✅ P9 |

## Hoja de ruta

| Fase | Entrega | Estado |
|---|---|---|
| — | Calendario propio, webhook de WhatsApp y simulador | ✅ |
| — | Reorganización como plataforma multiagente | ✅ |
| P0 | Multi-tenant: tenants, claves de API y WhatsApp por ISP, `tenant_id` en todo, contacto genérico | ✅ |
| P1 | Contrato del ERP, ERP simulado y cliente HTTP | ✅ |
| P2 | Tool Gateway: herramientas con permisos por agente y auditoría | ✅ |
| P3 | Orquestador LangGraph, router de intención, traspaso a humano, Langfuse | ✅ |
| P4 | A2 · Pagos | ✅ |
| P5 | Cola (Redis) y mensajes multimodales (voz) | ✅ |
| P6 | Base de conocimiento (pgvector) | ✅ |
| P7 | A2 · Soporte N1 y tickets | ✅ |
| P8 | A1 · Asistente interno | ✅ |
| P9 | A3 · Ventas de ISP (cobertura, órdenes de instalación) | ✅ |
| P10 | Panel web, límites de costo, cumplimiento de datos, despliegue | ✅ |

## Estructura

```
fuyu/
  main.py            ensambla núcleo + canales + módulos habilitados (AGENTES_HABILITADOS)
  nucleo/            config, db, seguridad, tiempo, teléfonos (sin lógica de negocio)
  canales/whatsapp/  cliente Meta, webhook, procesador, simulador, historial de mensajes
  agentes/
    base.py          contrato Agente (lo que el canal espera)
    modulo.py        ModuloAgente (lo que un agente aporta: routers, errores)
    ventas/ pagos/ soporte/ asistente/
  orquestador/       router de intención, grafo LangGraph, traspaso a humano, trazas Langfuse
  cola/              cola Redis con particiones y worker (python -m fuyu.cola.worker)
  conocimiento/      documentos, embeddings y búsqueda (pgvector)
  panel.py           panel web del ISP (estático, en fuyu/panel_web)
  tareas.py          retención de datos y seguimientos (python -m fuyu.tareas)
  gateway/           Tool Gateway: herramientas con permisos por agente y auditoría
  erp/               contrato (modelos), cliente HTTP y ERP simulado (mock/)
  admin/             operación de la plataforma (superadmin)
migrations/          Alembic (todas las tablas de la plataforma)
tests/               espejo de fuyu/
docs/                arquitectura y documento técnico
```

## Requisitos

- Python 3.11+
- Docker (para Postgres local)

## Arranque local

```powershell
docker compose up -d                       # Postgres (localhost:5433, bases fuyu y fuyu_test) y Redis (localhost:6380)
python -m venv .venv
.\.venv\Scripts\pip install -e ".[dev]"
copy .env.example .env                     # y completa ADMIN_API_KEY y CLAVE_SECRETOS
.\.venv\Scripts\alembic upgrade head
.\.venv\Scripts\uvicorn fuyu.main:app --reload
# Opcional, para probar la cola como en producción: REDIS_URL=redis://localhost:6380/0 en .env y, en otra terminal,
.\.venv\Scripts\python -m fuyu.cola.worker
```

Documentación interactiva: http://127.0.0.1:8000/docs (botón **Authorize** con la clave que corresponda).

## ISPs (tenants) y claves

Hay dos niveles de acceso, ambos con el header `X-API-Key`:

| Quién | Clave | Qué puede |
|---|---|---|
| Superadmin de la plataforma | `ADMIN_API_KEY` | Solo `/admin/*`: crear ISPs, módulos contratados, WhatsApp y claves |
| Un ISP | Su clave de API (`fk_...`) | Solo los datos de su ISP, y solo los módulos que tiene contratados |

Alta de un ISP (la clave se muestra una sola vez y en la base solo queda su hash):

```powershell
$h = @{ "X-API-Key" = "<ADMIN_API_KEY>" }
$t = Invoke-RestMethod -Method Post http://127.0.0.1:8000/admin/tenants -Headers $h -ContentType application/json `
     -Body '{"slug":"isp-andes","nombre":"ISP Andes","agentes":["ventas"]}'
Invoke-RestMethod -Method Patch http://127.0.0.1:8000/admin/tenants/$($t.id) -Headers $h -ContentType application/json `
     -Body '{"whatsapp_phone_number_id":"<id del número en Meta>","whatsapp_token":"<token>"}'
Invoke-RestMethod -Method Post http://127.0.0.1:8000/admin/tenants/$($t.id)/claves -Headers $h -ContentType application/json `
     -Body '{"nombre":"ERP producción"}'
```

| Método | Ruta | Qué hace |
|---|---|---|
| GET/POST | `/admin/tenants` | Listar y crear ISPs |
| GET/PATCH | `/admin/tenants/{id}` | Ver; cambiar nombre, `activo`, `agentes`, número y token de WhatsApp (el token se guarda cifrado) |
| POST | `/admin/tenants/{id}/rotar-ics` | Nuevo token del calendario iCal (invalida el anterior) |
| GET/POST/DELETE | `/admin/tenants/{id}/claves` | Listar, crear y revocar claves de API |

El webhook de WhatsApp es único: cada mensaje se atribuye al ISP dueño del número que lo recibió
(`metadata.phone_number_id`). Un número sin ISP activo se ignora. El anti-solape de citas es por ISP.

El tenant `fuyu` lo crea la migración 0003 con los datos que ya existían; créele una clave y su número desde `/admin`.

## Tests

```powershell
docker compose up -d
.\.venv\Scripts\python -m pytest
```

Los tests usan la base `fuyu_test` (se borra y recrea en cada corrida) y un reloj fijo:
miércoles 11 de noviembre de 2026, 08:00 hora de Ecuador.

## ERP

Los agentes leen y escriben datos del ISP solo a través de la API del ERP, descrita en el contrato
[docs/CONTRATO_ERP.md](docs/CONTRATO_ERP.md) (especificación en `docs/contrato-erp.openapi.json`, generada con
`python -m fuyu.erp.exportar`).

- `fuyu/erp/contrato.py`: modelos del contrato. `fuyu/erp/cliente.py`: `ClienteErp` (reintentos, `Idempotency-Key`).
- `fuyu/erp/mock/`: ERP simulado que implementa el contrato con datos de ejemplo (María Pérez con deuda, dos
  Juan Pérez para probar la desambiguación, un cliente suspendido por deuda, un incidente en Salcedo…).
  En dev se monta en `/erp-mock`; suelto: `uvicorn fuyu.erp.mock.app:app --port 9000`. Clave: `erp-mock-clave`.
- Cada ISP apunta a su ERP con `PATCH /admin/tenants/{id}` → `erp_url` y `erp_clave` (la clave se guarda cifrada).
  Para desarrollar: `erp_url=http://127.0.0.1:8000/erp-mock`, `erp_clave=erp-mock-clave`.

## Agregar un módulo de agente

1. Crear `fuyu/agentes/<nombre>/` con sus modelos, servicios y rutas.
2. Exponer `modulo = ModuloAgente(...)` en su `__init__.py`.
3. Registrarlo en `IMPLEMENTADOS` de `fuyu/agentes/__init__.py` e importar sus modelos en `migrations/env.py`.
4. Habilitarlo con `AGENTES_HABILITADOS=ventas,<nombre>`.

## Módulo de ventas · calendario

Las fechas se guardan en UTC y la API las devuelve en hora local (`America/Guayaquil`, `-05:00`).
Una fecha sin zona que envíes (`2026-11-13T10:00:00`) se interpreta como hora local.

Todos los endpoints, salvo `/health`, `/webhook` y `/calendario.ics`, piden el `X-API-Key` **del ISP** (que debe tener el módulo `ventas`).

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

El link de cada reunión lo crea `fuyu/agentes/ventas/calendario/reuniones.py`: `https://meet.jit.si/fuyu-<12 caracteres>`,
sin datos del cliente. Para cambiar a Zoom o Daily basta con otra clase que implemente `GeneradorLinks.generar()`.

## Canal WhatsApp

| Método | Ruta | Qué hace |
|---|---|---|
| GET | `/webhook` | Verificación de Meta (`hub.mode`, `hub.verify_token`, `hub.challenge`). |
| POST | `/webhook` | Valida `X-Hub-Signature-256` con `WHATSAPP_APP_SECRET`, responde 200 y procesa en background. |
| POST | `/simular` | Solo con `ENTORNO=dev`/`test` (pide la clave de un ISP; opera en su tenant). `{telefono, texto}` → lo que respondería el bot. |

Circuito de cada mensaje (`fuyu/canales/whatsapp/procesador.py`), igual para el webhook y para `/simular`:

1. Crea o carga el lead por teléfono normalizado.
2. Guarda el mensaje en `mensajes`. Si su `message_id` ya existía (Meta reenvía), lo ignora.
3. Actualiza `leads.ultimo_mensaje_entrante` (para la ventana de 24 h de la Fase 6).
4. Le pide la respuesta al bot y la envía; cada envío (o su error) queda en `mensajes`.

Los mensajes de un mismo número se procesan uno a la vez, en orden.

El cliente (`fuyu/canales/whatsapp/cliente.py`) envía texto, botones (máx. 3), listas (máx. 10 filas) y plantillas,
valida los límites de Meta antes de enviar y reintenta ante errores 429/5xx. Si el ISP no tiene token, lo
que se enviaría se escribe en el log.

Por ahora el agente es un eco (lo reemplaza el orquestador en P3). Para probar los mensajes interactivos escribe `botones` o `lista`.
Para simular que el cliente tocó un botón: `{"telefono": "0982892471", "respuesta_id": "op_1", "texto": "Opción 1"}`.
