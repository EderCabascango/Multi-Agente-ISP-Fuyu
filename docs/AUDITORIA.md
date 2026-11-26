# Guía para la auditoría

Estado al cierre de P10 (24-nov-2026). Lo que sigue separa **lo comprobado** de **lo que no se ha podido comprobar**, y lista
dónde conviene mirar con más desconfianza. Está escrito por quien construyó el sistema: contrasten, no lo tomen como cierto.

## 1. Cómo reproducir lo comprobado

```powershell
docker compose up -d                         # Postgres con pgvector (5433) y Redis (6380)
.\.venv\Scripts\pip install -e ".[dev]"
.\.venv\Scripts\python -m pytest             # 383 tests, ~2 min, contra un Postgres real (no SQLite)
.\.venv\Scripts\python -m fuyu.erp.exportar  # regenera el contrato OpenAPI; un test falla si docs/contrato_erp.openapi.json no coincide
```

Los tests recrean el esquema completo con las migraciones (`alembic upgrade head`, 0001→0013), así que **también prueban las migraciones**
(solo hacia adelante: ninguna prueba `downgrade`, y la 0003 es irreversible).

Además se hizo una prueba manual: migrar una base de desarrollo real (de la revisión 0002 a la 0013), arrancar `uvicorn`, crear un ISP
por `/admin`, y llamar a `/ready`, `/panel`, `/metricas`, `/simular`, `/documentos` y `/asistente/chat` por HTTP.

## 2. Lo que NO está comprobado contra servicios reales (el riesgo principal)

Todo el uso del LLM se probó con un **modelo falso** (`tests/orquestador/fake.py`) y todo el ERP con un **ERP simulado** escrito por nosotros.

| Qué | Estado | Riesgo |
|---|---|---|
| OpenAI/Azure: chat con herramientas, JSON, visión, transcripción, embeddings | Solo contra clientes falsos. Las versiones instaladas (`openai 3.x`, `langfuse 5.x`) son más nuevas que mi conocimiento de sus APIs; verifiqué que los nombres existen, no su comportamiento | Un parámetro rechazado por el proveedor rompe el flujo (el orquestador degrada a «pasa a una persona», pero no responde bien) |
| Nombres de modelo (`gpt-4o-mini`, `gpt-4o`, `whisper-1`, `text-embedding-3-small`) | Valores por defecto míos | Hay que confirmarlos con la cuenta real |
| Lectura de comprobantes con visión | Nunca se probó sobre un comprobante real | La precisión real y el costo son desconocidos; es el flujo con más dinero en juego |
| Langfuse | Solo el camino apagado y la validación de configuración | Las trazas podrían no salir o salir sin tenant |
| Conversión de audio con ffmpeg | **Comprobado en la imagen Docker** (ffmpeg 7.1, usuario no root): AMR-NB, AAC, OGG/Opus, OGG/Vorbis y MP4 → WAV mono 16 kHz de duración correcta; una lista HLS y un `ffconcat` que apuntaban a `/etc/passwd`, y bytes basura, fueron rechazados. El AMR de la prueba se armó a mano (este ffmpeg no lo codifica). No se probó con notas de voz reales de WhatsApp | Un códec raro de un teléfono concreto |
| Meta (WhatsApp Cloud API): descarga de medios, envío | Contra `httpx.MockTransport` | Formatos reales de audio (`audio/amr` no lo transcribe OpenAI) |
| ERP real | **El contrato 1.0 no está validado con el equipo del ERP** (P1b). Los nombres de permisos del asistente (`clientes.leer`, `estado_cuenta.leer`, `red.leer`) salen del simulador | Cambios de nombres/campos: se arreglan en `fuyu/erp/contrato.py` y se regenera el OpenAPI |
| Rendimiento y carga | Sin pruebas de carga | No se sabe cuántos mensajes/seg soporta un worker; el hash perceptual compara contra los últimos 5000 comprobantes en Python |
| Panel web (`/panel`) | Se sirve y su JS pasa `node --check`, pero **nunca se ejecutó en un navegador** | Puede haber errores de interfaz |
| Imagen Docker / `docker-compose.prod.yml` | La imagen se construyó y arrancó contra la base de desarrollo (`/health`, `/ready`, `/panel` responden; corre como usuario no root; `alembic current` = 0013). Esa prueba descubrió que `pgvector`, `pypdf` y `python-multipart` faltaban en `pyproject.toml` (los tests no lo veían porque corren en un entorno con todo instalado): corregido. El compose de producción **no se levantó completo** (worker, tareas y Redis juntos) | Revisar variables y red al primer despliegue |

### Smoke test con proveedores reales (staging)

`scripts/smoke_proveedores.py` (no lo recoge `pytest`; gasta centavos de crédito real). Con el `.env` de staging:

```
python scripts/smoke_proveedores.py --audio muestras/nota.ogg --imagen muestras/comprobante.jpg
python scripts/smoke_proveedores.py --omitir whisper vision --json     # solo chat, embeddings y Langfuse
```

Pasos: **chat** (router con JSON válido + modelo grande con herramienta, ida y vuelta), **embeddings** (dimensión == `vector(1536)` del esquema y de la
base, y que «internet lento» se parezca más a «conexión lenta» que a una receta), **whisper** (`--audio`, con ffmpeg si está), **vision** (`--imagen`,
un comprobante de PRUEBA), **langfuse** (credenciales, traza y flush). Salida 0 = todo bien, 1 = algún fallo (`--estricto`: también los omitidos),
2 = falta configuración. Use solo audios e imágenes de prueba. La lógica del script se prueba con un proveedor falso en `tests/scripts/`.

## 3. Lo que cambia respecto al producto original (una brecha a tener presente)

El repositorio nació como un agente de **ventas con calendario propio** (reuniones comerciales de Fuyu, fases 1 y 2). Ese calendario y su API
siguen ahí y con tests, pero **el orquestador nuevo no los usa**: el agente de ventas de P9 vende planes de ISP a través del ERP. El tenant
Fuyu (sin ERP configurado) no tiene hoy un agente conversacional que agende reuniones; sus endpoints de calendario funcionan, pero nadie los
llama desde el chat. Si ese caso de uso sigue vigente, falta una herramienta de agenda para el agente (el diseño lo permite: es una
herramienta más del gateway).

## 4. Decisiones de seguridad para revisar

1. **El número de WhatsApp es el canal, no la identidad** (cambiado el 25-nov-2026; antes el teléfono bastaba para ver la deuda). Quien escribe
   puede ser un familiar. Niveles (`fuyu/identidad/`): *ninguno* (solo información pública); *número* (escribe desde el número registrado
   de UN cliente: posible titular, puede registrar un pago o abrir un ticket sin dar la cédula, pero no recibe ningún dato); *básica*
   (la cédula del titular, `verificar_cedula`: lo que necesita un familiar); *fuerte* (cédula + código de un solo uso por WhatsApp al
   número REGISTRADO del titular: solo así se hablan saldos, deudas y datos confidenciales). Cada herramienta declara su nivel mínimo
   (`gateway/catalogo.py`). Se guarda aparte quién escribió, qué dijo ser («hijo») y desde qué número; viaja con el pago y el ticket.
   Anti-enumeración: tras N cédulas erradas el número queda bloqueado un rato y la respuesta es siempre la misma exista o no el cliente.
   **Límite conocido:** el nivel *número* lo cumple también un chip reciclado o robado (puede registrar pagos pendientes y tickets, nada
   más), y si quien escribe ES el número registrado el código le llega a él mismo y no protege; haría falta otro canal (p. ej. el correo
   del cliente). Fuera de las 24 h el código exige una plantilla de autenticación aprobada por Meta (`plantilla_codigo_verificacion`);
   sin ella el nivel fuerte no está disponible, pero pagos y tickets siguen. Los tiempos (vigencia del nivel, del código, intentos,
   bloqueo) están en `nucleo/config.py` (`verif_*`), globales por ahora, no por ISP.
2. **El modelo nunca elige a qué cliente se refiere una acción**: `cliente_id` lo fija la plataforma y los argumentos que lo intentan
   (`extra=forbid`) se rechazan. `decidir_pago` no existe: ningún agente aprueba pagos. Un cliente puede, con prompt injection, hacer que el
   agente llame herramientas de su propio alcance con datos inventados (p. ej. `registrar_pago` por texto con riesgo fijo 50); el límite es
   que todo pago nace `pendiente_validacion`.
3. **Aislamiento entre ISPs**: es un filtro `tenant_id` manual en cada consulta (sin Row Level Security). Lo defienden `tests/test_aislamiento.py`,
   un test que exige `tenant_id` en toda tabla, y pruebas de aislamiento por módulo. Una consulta nueva que olvide el filtro **no la detecta
   ningún test automáticamente**: es el punto a revisar con más cuidado (`grep -rn "select(" fuyu`).
4. **Autenticación**: claves de API por ISP (solo se guarda su SHA-256) y una clave de superadmin única, sin rotación ni registro de acciones
   de admin. La clave de un ISP no abre `/admin` y la de superadmin no abre datos de un ISP (probado).
5. **SSRF**: `erp_url` y `traspaso_webhook_url` los fija el superadmin y la plataforma hace peticiones a ellas; no hay lista de destinos
   permitidos ni bloqueo de redes privadas.
6. **Prompt injection**: el texto del cliente, de los documentos y de las imágenes se declara como dato en los prompts; la defensa real es
   estructural (herramientas con permisos, identidad fijada, pagos pendientes), no que el modelo «obedezca» el prompt.
7. **Secretos**: tokens de WhatsApp, claves del ERP y secretos de webhook cifrados con Fernet (`CLAVE_SECRETOS`); sin rotación automática.
8. **Panel**: CSP estricta (sin scripts en línea, sin recursos externos), texto de la API insertado solo con `textContent`. La clave del ISP vive
   en `sessionStorage` (un XSS la expondría; la CSP lo dificulta).

## 5. Cumplimiento de datos personales (Ecuador): lo que falta decidir con un abogado

- Hay aviso en el primer mensaje, acceso, supresión y retención programada. El aviso ya informa que los mensajes, audios e imágenes de
  comprobantes se procesan con IA y proveedores en otros países, pero el texto del cliente va a **OpenAI** (y a **Langfuse**, que guarda los
  mensajes en sus trazas) y las fotos de comprobantes también: sigue haciendo falta la **base legal y los contratos** con esos proveedores
  (transferencia internacional). No hay enmascarado de datos en las trazas de Langfuse; sí en la auditoría de herramientas (últimos 4 dígitos).
- Redis guarda mensajes (con datos personales) mientras están en cola; los «muertos» no caducan solos.
- Los respaldos de Postgres conservan lo ya borrado hasta que ellos mismos caduquen.
- La supresión no toca el ERP (los datos del cliente allí son del ISP).

## 6. Deuda técnica reconocida

Está en `docs/ARQUITECTURA.md` → «Deuda conocida» (tabla con la fase donde se atiende). Resumen de lo más relevante:
Row Level Security; búsqueda vectorial con filtro por ISP (puede devolver menos resultados con muchos ISPs); avisos fuera de la ventana de
24 h de WhatsApp (faltan plantillas de Meta); reintento de eventos del ERP con resultado `error`; OCR para PDF escaneados; lectura de la foto
de la planilla en ventas; calendario de visitas técnicas compartido entre ventas y soporte; zona horaria, país y duración de cita todavía
globales y no por ISP (P0b); sin pruebas de `downgrade` de migraciones.

## 7. Dónde mirar primero (sugerencia)

| Para auditar… | Empiece por |
|---|---|
| Que ningún agente haga lo que no debe | `fuyu/gateway/catalogo.py` (quién puede qué) y `fuyu/gateway/gateway.py` (permisos, auditoría) |
| Antifraude de pagos | `fuyu/agentes/pagos/comprobante.py` (validaciones y puntajes) y `servicio.py` |
| Que nada se pierda ni se duplique | `fuyu/cola/redis.py`, `fuyu/cola/worker.py`, `fuyu/canales/whatsapp/procesador.py` |
| Qué hace el modelo con cada mensaje | `fuyu/orquestador/grafo.py`, `intencion.py`, `agente_llm.py`, prompts en `fuyu/agentes/*/prompt.py` |
| Aislamiento entre ISPs | `tests/test_aislamiento.py` y las consultas con `tenant_id` |
| Costos y privacidad | `fuyu/orquestador/uso.py`, `limites.py`, `fuyu/privacidad.py`, `fuyu/tareas.py` |
| El contrato con el ERP | `fuyu/erp/contrato.py`, `docs/CONTRATO_ERP.md`, `docs/contrato_erp.openapi.json` |

## 8. Mapa de fases

| Fase | Qué entrega | Commit |
|---|---|---|
| P0 multi-tenant · P1 contrato ERP | tenants, claves, aislamiento · contrato, ERP simulado, cliente | `9f9ec2c` · `234fc9d` |
| P2 Tool Gateway | herramientas con permisos por agente y auditoría | `049a576` |
| P3 orquestador | router, grafo LangGraph, traspaso a humano, Langfuse | `8c0236b` |
| P4 pagos | comprobantes, antifraude, eventos del ERP | `da003ac` |
| P5 cola y voz | Redis con particiones, worker, notas de voz | `4884dc8` |
| P6 conocimiento | pgvector, ingesta, búsqueda con citas | `65d3dab` |
| P7 soporte · P8 asistente | tickets con guardas · chat interno con permisos | `8868d81` |
| P9 ventas de ISP | horarios, guardas, seguimiento | `64b3302` |
| P10 operación | costos, privacidad, métricas, panel, despliegue | `4d72dfc` |
