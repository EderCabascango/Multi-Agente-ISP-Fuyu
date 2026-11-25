# Despliegue

La plataforma son tres procesos de la misma imagen (`Dockerfile`) más Postgres (con pgvector) y Redis.

| Proceso | Comando | Réplicas |
|---|---|---|
| API | `uvicorn fuyu.main:app` | las que haga falta (sin estado) |
| Worker de la cola | `python -m fuyu.cola.worker [--particiones 0,1]` | varias; cada partición la atiende **un** hilo de **un** worker (ver abajo) |
| Tareas | `python -m fuyu.tareas --cada 300` | **una** (un candado en Postgres evita que dos corran a la vez) |
| Migraciones | `alembic upgrade head` | una vez por versión, antes de arrancar los demás |

`docker compose -f docker-compose.prod.yml up -d --build` levanta todo en un servidor.

## Variables obligatorias en producción (`ENTORNO=prod`; sin ellas la API no arranca)

`ADMIN_API_KEY`, `CLAVE_SECRETOS`, `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN`, `OPENAI_API_KEY`, `LANGFUSE_PUBLIC_KEY`,
`LANGFUSE_SECRET_KEY`, `REDIS_URL`, `DATABASE_URL`. El resto tiene valores por defecto (ver `.env.example`).

## Puesta en marcha de un ISP nuevo

Con la clave de superadmin (`/admin/*`):
1. `POST /admin/tenants` con `slug`, `nombre` y los módulos contratados (`ventas`, `pagos`, `soporte`, `asistente`).
2. `PATCH /admin/tenants/{id}`: `whatsapp_phone_number_id` y `whatsapp_token` (número del ISP en Meta), `erp_url` y `erp_clave`,
   `erp_webhook_secreto` (el ERP firma con él sus eventos), `cuentas_pago` (para validar comprobantes), `politica_privacidad_url`,
   `limite_tokens_mes` y, si quiere aviso de traspasos, `traspaso_webhook_url`.
3. `POST /admin/tenants/{id}/claves`: la clave de API del ISP (se muestra una sola vez). Con ella entra al panel (`/panel`).
4. En Meta, el webhook apunta a `https://<dominio>/webhook` con el `WHATSAPP_VERIFY_TOKEN`.
5. El ISP sube sus documentos (`/panel` → Conocimiento) y su ERP manda eventos a `POST /erp/eventos`.

## Operación

- **Salud:** `GET /health` (versión y módulos) y `GET /ready` (503 si la base o Redis no responden). La imagen ya trae `HEALTHCHECK`.
- **Cola:** `GET /admin/cola` (pendientes, en proceso, muertos). Un mensaje que falla 3 veces va a `muertos`; tras arreglar la causa,
  `POST /admin/cola/muertos/reencolar`. Redis debe tener persistencia (`appendonly yes`, ya en el compose).
- **Reintentos:** un mensaje que falla se difiere con retroceso (`COLA_RETROCESO_S`, se duplica en cada intento) sin frenar a los demás clientes; `GET /admin/cola`
  muestra `diferidos` y `muertos`.
- **Plantillas de WhatsApp (HSM):** para avisar de un pago pasadas 24 h, cree en Meta dos plantillas de categoría *utility* con un parámetro `{{1}}` (monto / motivo) y
  regístrelas con `PATCH /admin/tenants/{id}` (`plantilla_pago_aprobado`, `plantilla_pago_rechazado`, `plantilla_idioma`). Meta debe aprobarlas antes.
- **Escalar workers:** el orden por cliente se garantiza porque cada partición la lee un solo hilo. Para repartir entre procesos,
  asigne particiones distintas a cada uno (`--particiones 0,1` y `--particiones 2,3`). Dos workers sobre la misma partición pueden
  desordenar mensajes. `COLA_PARTICIONES` (4 por defecto) es el techo de paralelismo; cambiarlo con mensajes en cola cambia a qué
  partición cae cada cliente: vacíe la cola antes.
- **Trazas y costos:** Langfuse (una traza por mensaje, etiquetada `tenant:<slug>`) y `GET /metricas` (uso de tokens del mes).
- **Respaldo:** Postgres es la única fuente de verdad (más Redis para lo que está en tránsito): `pg_dump` periódico. Los respaldos
  contienen datos personales y comprobantes: cífrelos y aplique la misma retención.
- **Rotación de `CLAVE_SECRETOS`:** obliga a recargar los tokens de WhatsApp y las claves del ERP de cada ISP (están cifrados con ella).

## Seguridad: lo que hay que poner fuera de la aplicación

- TLS en un proxy delante de la API; la API confía en `X-Forwarded-*` (`--proxy-headers`), así que no la exponga directamente a Internet.
- Postgres y Redis solo en la red privada; el compose no los publica.
- Limite en el proxy el tamaño del cuerpo (los PDF de conocimiento admiten hasta 10 MB) y el ritmo de `/webhook` por IP de Meta.
- `/panel` es estático y la clave del ISP vive solo en la pestaña del navegador; sirva el panel por HTTPS.
