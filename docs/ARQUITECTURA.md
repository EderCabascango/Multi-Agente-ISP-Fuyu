# Arquitectura de la plataforma

Fuente: [Fuyu_Arquitectura_Agentes_IA_ERP_ISP.pdf](Fuyu_Arquitectura_Agentes_IA_ERP_ISP.pdf). Este documento
recoge las decisiones de implementación y se actualiza con cada fase.

## Principios

1. **Datos exactos por herramientas, nunca por RAG.** Saldos, facturas, estado de servicio y pagos se
   consultan al ERP vía Tool Gateway. El RAG solo responde políticas, planes y procedimientos.
2. **El ERP es el único dueño de sus datos.** Los agentes no acceden a su base; usan su API REST.
3. **Módulos enchufables.** Cada agente es un paquete en `fuyu/agentes/<nombre>` que expone un `ModuloAgente`.
   `AGENTES_HABILITADOS` define qué módulos se despliegan; cada tenant tiene los que contrató (`tenants.agentes`).
4. **Mínimo privilegio.** Cada agente solo recibe las herramientas que necesita (P2).
5. **Multi-tenant desde el modelo de datos.** `tenant_id` en toda tabla (hecho) y, cuando existan, en vectores y logs.
6. **Acciones críticas con humano.** La v1 de pagos nunca aprueba sola; el texto del cliente nunca es una instrucción.

## Capas

```
canales/       transporte (WhatsApp hoy; chat web del ERP en A1)   → convierten todo a un mensaje normalizado
orquestador/   router de intención + grafo LangGraph (P3)           → decide qué agente atiende
agentes/       ventas · pagos · soporte · asistente                 → lógica de cada módulo
gateway/       herramientas del ERP con permisos y auditoría (P2)   → única salida hacia el ERP
erp/           cliente del ERP real y mock (P1)
conocimiento/  ingesta, embeddings, pgvector (P6)
nucleo/        config, db, seguridad, tiempo, teléfonos
```

Dependencias permitidas: `agentes → gateway/conocimiento → nucleo`; `canales → agentes (contrato) → nucleo`.
Un agente nunca importa a otro: se comunican a través del orquestador.

## Multi-tenant (P0, hecho)

- `tenants`: un ISP. Define los **módulos contratados** (`agentes`), su `ics_token` y su número de WhatsApp.
- `claves_api`: claves por tenant (solo hash SHA-256; se muestran una vez; revocables).
- `contactos`: la persona que escribe, única por (tenant, teléfono). Los agentes cuelgan sus datos de ella
  (`leads` de ventas apunta a `contactos`); el canal ya no depende de ningún agente.
- Toda tabla de datos lleva `tenant_id` (`PorTenant`); un test falla si aparece una tabla sin él.
- Autenticación en dos niveles: superadmin (`/admin/*`) y clave de tenant (`tenant_actual` / `requiere_agente`).
  La clave de un ISP no abre `/admin` y la de superadmin no abre datos de ISPs.
- Webhook único: el mensaje se atribuye al tenant por `metadata.phone_number_id`; el token de WhatsApp de cada
  ISP se guarda cifrado (Fernet, `CLAVE_SECRETOS`).
- El anti-solape de citas es por tenant (`EXCLUDE ... tenant_id WITH =`).
- `tests/test_aislamiento.py` cubre leads, horarios, bloqueos, citas, disponibilidad, iCal, webhook y simulador.

## ERP (P1, hecho)

- `fuyu/erp/contrato.py` es la fuente de verdad de lo que el ERP debe exponer; de ahí salen el ERP simulado, el
  cliente y el OpenAPI que se entrega a Dani (`docs/contrato_erp.openapi.json`). Un test falla si el archivo
  publicado no coincide con el código.
- `ClienteErp` es la única forma de leer datos del ISP. GET con reintentos; POST con `Idempotency-Key` (un reintento
  nunca duplica un pago, ticket u orden); `PATCH` de decisión de pago sin reintentos.
- Errores tipados (`ErpNoEncontrado`, `ErpConflicto`, `ErpDatosInvalidos`, `ErpNoAutorizado`, `ErpNoDisponible`) para
  que cada agente decida qué decirle al cliente.
- La url y la clave del ERP de cada ISP viven en su tenant (clave cifrada). Sin configurar, `erp_de_tenant` falla
  con un error explícito, no con datos inventados.
- El webhook ERP → plataforma (`POST /erp/eventos`) se implementó en P4 (ver abajo).

## Tool Gateway (P2, hecho)

`fuyu/gateway/` es la única salida de los agentes hacia el ERP. Uso: `ToolGateway(db, Contexto(tenant, agente,
conversacion, contacto)).esquemas()` entrega las herramientas al LLM y `.ejecutar(nombre, argumentos)` las corre.

- **Mínimo privilegio:** `CATALOGO` (`catalogo.py`) declara qué agentes pueden usar cada herramienta; un agente que el
  ISP no contrató, o un ISP inactivo, no obtiene ninguna. `decidir_pago` no existe: aprobar/rechazar es siempre humano.
- **El modelo no elige a quién:** `cliente_id`, el teléfono del prospecto y el origen los fija la plataforma
  (`Contexto`). Las entradas son `extra=forbid`, así que un `cliente_id` que invente el modelo se rechaza.
  `identificar_cliente` resuelve al cliente por el teléfono de la conversación; `consultar_ticket` no revela
  tickets de otras personas; `verificar_pago_duplicado` no devuelve pagos ajenos.
- **Errores seguros:** el modelo recibe códigos estables (`no_permitido`, `argumentos_invalidos`,
  `cliente_no_identificado`, `no_encontrado`, `rechazado_por_erp`, `erp_no_disponible`, `erp_no_configurado`), sin
  detalles internos del ERP.
- **Idempotencia:** la clave de cada escritura es hash(tenant, conversación, herramienta, argumentos); repetir la
  llamada no duplica pagos, tickets ni órdenes.
- **Auditoría:** cada intento (también los denegados) se guarda en `llamadas_herramienta` (por tenant); las
  escrituras exitosas además se registran en la auditoría del ERP (mejor esfuerzo).
- Es una API en proceso (los agentes corren en la misma plataforma), no un servicio HTTP aparte.
- Sin herramientas todavía para el asistente interno (A1): necesitan los permisos del usuario del ERP (P8).

## Orquestador (P3, hecho)

`fuyu/orquestador/` es el `Agente` que usa el canal (reemplaza al eco cuando hay `OPENAI_API_KEY`). Cada mensaje corre
un grafo LangGraph: `reglas → clasificar → agente | saludo | traspaso`.

- **Reglas sin modelo:** pedir una persona o mencionar abogados/denuncias/Arcotel pasa a humano sin llamar al LLM.
- **Dos formas de avisar a una persona.** El bot **se calla** (`contactos.modo = humano`) solo si el cliente la pide,
  está molesto o es un tema legal (o se agotó el límite mensual). En los demás casos (comprobante sospechoso, error
  técnico, módulo no contratado, el agente necesita ayuda) la conversación queda **para revisión** (`traspaso_en` con
  `modo = bot`), se avisa una sola vez y el bot sigue atendiendo. Ambas aparecen en la bandeja.
- **Router:** el modelo pequeño devuelve `{intencion, confianza, enojo, pide_persona}`. `humano` sin pedir persona
  responde que eso no se puede hacer; un JSON inválido responde el saludo. Con confianza menor que `LLM_CONFIANZA_MINIMA` no se pasa a humano: si
  hay un tema reconocible lo atiende ese agente y, si no, se responde el saludo. `deuda` y `pago` van
  al agente de pagos. Un módulo que el ISP no contrató también pasa a humano. `otro` (saludos, «gracias») sigue con el
  agente que llevaba (`contactos.agente_activo`) o responde un saludo fijo con lo que ese ISP ofrece.
- **Agentes:** bucle del modelo grande con las herramientas del gateway (más `pasar_a_humano`), máximo
  `LLM_MAX_PASOS`. Las instrucciones viven en `fuyu/agentes/<agente>/prompt.py` y las reglas comunes en
  `prompts_base.py`. Si agota los pasos o responde vacío, pasa a humano.
- **Identidad:** antes de que el modelo actúe, la plataforma ejecuta `identificar_cliente` con el teléfono del chat y
  se lo informa en el prompt; la identidad no depende de lo que el modelo decida.
- **Memoria:** los últimos `HISTORIAL_MENSAJES` mensajes guardados del contacto (no se guarda el razonamiento
  intermedio de herramientas).
- **Traspaso a humano:** `contactos.modo='humano'` + motivo + hora. El bot calla hasta `POST /conversaciones/{id}/liberar`.
  Bandeja: `GET /conversaciones/humano`; `POST /conversaciones/{id}/tomar` para intervenir a mano. Todo filtrado por tenant.
- **Nunca en silencio:** si el modelo o la plataforma fallan, el cliente recibe una disculpa y la conversación pasa a humano.
- **LLM:** interfaz `ModeloLLM`; implementación `ModeloOpenAI` (OpenAI, Azure con `AZURE_OPENAI_ENDPOINT`, o endpoint
  compatible con `OPENAI_BASE_URL`). Los tests usan un modelo falso, sin red.
- **Langfuse:** una traza por mensaje con `user_id=tenant:contacto`, `session_id=conversación` y la etiqueta
  `tenant:<slug>`; las llamadas al LLM cuelgan de ella con modelo, tokens y costo. Sin claves queda apagado; en prod las
  claves son obligatorias.

## Agente de pagos (P4, hecho)

Una imagen que envía un cliente de un ISP con el módulo `pagos` ya no se rechaza: `agentes/pagos/servicio.py` la procesa
antes de que intervenga el agente (el modelo no decide nada de esto).

1. **Descarga y valida** la imagen (JPEG/PNG/WebP real, tamaño máximo) con el token del ISP; calcula un hash perceptual (dHash).
2. **Misma imagen del mismo cliente:** responde «ya la recibí» sin gastar una llamada al modelo.
3. **Lectura con visión** (modelo grande): `{es_comprobante, legible, banco, nro_transaccion, monto, fecha, cuenta_destino,
   titular, confianza}`. El texto escrito dentro de la imagen se trata como dato. No es comprobante o es ilegible: texto fijo.
4. **Validaciones y riesgo (0–100):** imagen reutilizada por otro cliente (+80), transacción de otro cliente en el ERP (+80),
   cuenta destino fuera de `tenants.cuentas_pago` (+40; sin cuentas configuradas +10), fecha futura (+50) o de más de 30 días
   (+25), monto sin deuda o mayor que la deuda (+10), lectura dudosa (+25). El monto se clasifica total/parcial/excedente.
5. **Bloqueos:** reutilización o transacción ajena pasan a una persona (nada se registra); transacción ya registrada a su
   nombre se le avisa al cliente. El resto solo sube el riesgo.
6. **Confirmación:** el agente repite los datos leídos y, si el cliente confirma, llama `registrar_comprobante`. Los datos,
   el hash, el riesgo y las validaciones los pone la plataforma desde el comprobante guardado (`comprobantes.pago`): el modelo
   no puede cambiar el monto ni su propio puntaje. El pago nace `pendiente_validacion`; **v1 nunca aprueba**. El puntaje no se
   le dice al cliente ni llega al modelo.
7. **Pago solo con texto:** `registrar_pago` con riesgo fijo 50 puesto por la plataforma.
8. **Retención:** `expira` = 30 días; `purgar_imagenes_vencidas` borra la imagen y conserva hash, datos y validaciones.

### Eventos del ERP (P4)

`fuyu/erp/eventos.py`. El ERP avisa a `POST /erp/eventos` con la clave de API del ISP (para saber de qué ISP es) y
`X-ERP-Signature: sha256=<HMAC del cuerpo crudo>` con un secreto por ISP (`erp_webhook_secreto`, cifrado). Sin secreto
configurado o con firma mala: 401. El `id` del evento se guarda (`eventos_erp`) y un reenvío se confirma sin avisar de nuevo.
Avisos al cliente por WhatsApp: `pago.aprobado`, `pago.rechazado` (con motivo), `servicio.reactivado`, `ticket.cerrado`.
El teléfono sale de `GET /clientes/{id}` (agregado al contrato) y solo se avisa a un contacto que ya conversó con el bot en
ese ISP. Resultado por evento: `notificado`, `sin_ventana`, `sin_contacto`, `sin_aviso` o `error`.

## Cola y voz (P5, hecho)

**Cola** (`fuyu/cola/`). Con `REDIS_URL` el webhook solo valida la firma, encola cada mensaje y responde 200; los workers
(`python -m fuyu.cola.worker [--particiones 0,1]`) los procesan. Sin `REDIS_URL` (desarrollo) todo sigue en el mismo proceso.
- **Orden:** el cliente (número de WhatsApp del ISP + teléfono) cae siempre en la misma partición (`COLA_PARTICIONES`) y un solo
  hilo atiende cada partición: sus mensajes salen en el orden en que llegaron. Más particiones, más clientes en paralelo; para
  repartir entre procesos se asignan particiones distintas a cada uno.
- **Confiabilidad:** el mensaje pasa de `cola:p` a `proceso:p` (LMOVE) y solo se borra al confirmarlo. Un worker que muere deja
  su mensaje en `proceso:p` y el siguiente lo recupera al arrancar. Un fallo lo reencola **al frente** (no rompe el orden) con
  un contador; tras `COLA_MAX_INTENTOS` va a `muertos` (`GET /admin/cola`, `POST /admin/cola/muertos/reencolar`).
- **Sin respuestas duplicadas:** `mensajes.procesado` queda en falso hasta que el agente responde. Un reintento de la cola retoma
  un mensaje guardado pero nunca respondido; un reenvío de Meta de uno ya respondido se ignora como siempre.
- Si Redis no responde al encolar, el webhook devuelve 503 y Meta reintenta (lo ya encolado se deduplica por `message_id`).
- En prod `REDIS_URL` es obligatorio. `docker compose up -d redis` levanta uno local (puerto 6380, con persistencia).

**Voz.** Una nota de voz se descarga, se transcribe (`llm_modelo_transcripcion`, español) y desde ahí es un mensaje de texto:
mismas reglas de traspaso, mismo router y mismos agentes. El audio **no se guarda**: solo la transcripción, que reemplaza el
texto vacío del mensaje (así entra al historial). Sobre `AUDIO_MAX_BYTES` se pide resumir por escrito; si no se entiende,
que lo escriba; si el proveedor falla, pasa a una persona.

## Base de conocimiento (P6, hecho)

`fuyu/conocimiento/`. Postgres con **pgvector** (imagen `pgvector/pgvector:pg16`; la migración 0010 crea la extensión).
- **Ingesta** (`POST /documentos`, multipart): PDF (por página), MD o TXT. Se parte en fragmentos de ~900 caracteres que respetan
  párrafos (con 150 de solape), se calculan los embeddings (`LLM_MODELO_EMBEDDINGS`, 1536 dimensiones) y se guardan. Los embeddings
  se piden **antes** de tocar la base: si el proveedor falla no queda nada a medias.
- **Versiones:** mismo nombre = versión nueva y la anterior queda inactiva en la misma transacción («al reemplazar un plan se
  desactiva el anterior»); el mismo contenido no hace nada; `DELETE` desactiva. Solo los documentos activos se buscan.
- **Búsqueda** (`buscar_conocimiento`, herramienta del gateway para soporte, ventas, pagos y asistente): coseno con índice HNSW,
  siempre filtrada por `tenant_id`, con umbral de similitud (`CONOCIMIENTO_UMBRAL`). Sin resultados, la herramienta le dice al
  modelo que no invente. Cada resultado trae su cita (`documento vN, pág. X`).
- Un PDF escaneado (sin texto) se rechaza: hace falta OCR antes.

## Soporte N1 (P7, hecho)

`agentes/soporte` ya es un módulo contratable. Además de las instrucciones (servicio → incidentes → guía de la base de
conocimiento → ticket), la **plataforma** impide los tickets que no corresponden aunque el modelo insista: un servicio
`suspendido_por_deuda` no es una falla técnica (`suspendido_por_deuda`), y con un incidente masivo en la zona no se abre un ticket
duplicado (`incidente_activo`). Los de facturación sí se permiten. `ticket.cerrado` ya avisa al cliente (eventos del ERP, P4).

## Asistente interno (P8, hecho)

`POST /asistente/chat` (módulo `asistente`): lo llama el backend del ERP con la clave de API del ISP y el JWT de la persona
(`Authorization: Bearer`); el navegador nunca tiene la clave del ISP.
- **Permisos heredados:** el usuario y sus permisos se piden al ERP en cada llamada (`GET /usuarios/me`). Cada herramienta exige un
  permiso (`clientes.leer`, `estado_cuenta.leer`, `red.leer`); sin él, ni se la ofrece al modelo ni se ejecuta (se audita como
  `denegado`). Un cobrador no ve IP/ONU. Los nombres de permisos son los del ERP simulado y hay que validarlos con Dani.
- **Datos vs. documentos:** no hay un clasificador aparte: el modelo elige entre las herramientas del ERP y `buscar_conocimiento`
  (o ambas, para preguntas mixtas). Es equivalente al router de §3.2 y evita una llamada más.
- **Fuentes:** las arma la plataforma con lo que las herramientas realmente consultaron (documento y versión/página, o registro del ERP),
  no el modelo.
- **Solo lectura**; sin traspaso a humano. Homónimos: `buscar_cliente` avisa y el prompt pide cédula o código.
- **Memoria:** los últimos 8 turnos de la misma sesión y el mismo usuario (`asistente_turnos`); no se mezcla entre personas.
- **Valoración:** `POST /asistente/respuestas/{id}/valoracion` (1 / -1) solo de quien recibió la respuesta.

## Ventas de ISP (P9, hecho)

Flujo del agente de ventas (§5.2): calificación → plan (`listar_planes` + documentos vigentes) → cobertura → datos del
prospecto → `crear_prospecto` → horarios (`consultar_horarios_instalacion`, nuevo en el contrato: `GET /instalaciones/disponibilidad`)
→ `crear_orden_instalacion` con `fecha_visita` (queda `agendada`; un horario ya tomado devuelve 409).
- **Guardas de la plataforma:** un plan de empresa no se cierra solo (`requiere_humano`) y un plan inexistente o descontinuado se
  rechaza (`plan_no_vigente`); el agente nunca vende lo que el ERP no lista.
- **Seguimiento automático** (`agentes/ventas/seguimiento.py`, lo ejecuta `fuyu.tareas`): al prospecto con `agente_activo=ventas`, sin
  orden, que escribió hace entre 1 y 20 h (dentro de la ventana gratuita de 24 h de WhatsApp), se le escribe **una sola vez** y solo entre 08:30 y 19:30 en la hora local **del ISP**.
- La foto de la planilla de servicios todavía no se lee: el agente avisa que la revisará el técnico.

## Operación, costos y cumplimiento (P10, hecho)

- **Costos:** cada mensaje se mide (`MedidorLLM`) y se acumula por ISP y mes (`uso_llm`). Con `tenants.limite_tokens_mes`, al
  alcanzarlo las conversaciones pasan a una persona sin llamar más al modelo. Límite por número de cliente (`LIMITE_MENSAJES_POR_MINUTO`/`_DIA`,
  compartido entre workers con Redis): se avisa una vez y se ignora el resto de esa ventana.
- **Privacidad:** el primer mensaje de cada contacto lleva el aviso (finalidad, retención, derecho a borrar y la política del ISP si
  la publicó). Acceso (`GET /contactos/{id}/datos`) y supresión (`DELETE /contactos/{id}`: mensajes, comprobantes con su imagen, datos
  comerciales; de la auditoría se vacían los argumentos). Los datos del cliente en el ERP son del ISP y no se tocan.
- **Retención** (`python -m fuyu.tareas`): imágenes de comprobantes a los 30 días, mensajes a los 365 y argumentos de auditoría a los 90.
  Los audios nunca se guardan.
- **Métricas:** `GET /metricas?dias=N`: escalamiento, mensajes, errores de herramientas, pagos por riesgo, conversión de ventas,
  uso del asistente por rol y valoración, tokens del mes. **Panel** `/panel`: resumen, bandeja de conversaciones que esperan a una
  persona (devolver al bot) y documentos.
- **Traspasos:** además de la bandeja, `traspaso_webhook_url` recibe un POST firmado (HMAC con el secreto del ISP) cuando entra uno.
- **Despliegue:** `Dockerfile`, `docker-compose.prod.yml`, `/ready`; ver `DESPLIEGUE.md`.

## Endurecimiento — lote 1 (zona horaria y tareas)

- `tenants.zona_horaria` (IANA, por defecto `America/Guayaquil`, validada en la API) y `tenants.pais` (ISO, `EC`). El «hoy» con que se valida la fecha
  de un comprobante es el día **del ISP**: a las 21:00 en Ecuador ya es el día siguiente en UTC y compararlo contra UTC fallaría en ambos sentidos.
- `fuyu.tareas`: cada tarea corre bajo su propio `pg_try_advisory_lock(hashtext('fuyu_tarea_<nombre>'))` en una conexión propia; si otra
  instancia ya la corre, se omite (`None` en el resultado) y las demás siguen; el candado se libera aunque la tarea falle o el proceso muera.

## Endurecimiento — lote 2 (privacidad y aislamiento)

- **Auditoría sin datos personales** (`gateway/redaccion.py`): antes de guardar en `llamadas_herramienta`, los argumentos y el detalle se
  redactan: toda secuencia de 8 o más dígitos (cédula, RUC, cuenta, tarjeta, teléfono) y los campos `cedula`/`ruc`/`cuenta*`/`tarjeta*`
  quedan con solo los últimos 4 dígitos visibles; fechas, montos y referencias cortas no se tocan. Es idempotente. La herramienta sí recibe
  el dato completo: la redacción es solo de lo que se persiste.
- **Aviso LOPDP:** el aviso del primer mensaje dice que mensajes, audios e imágenes de comprobantes se procesan con servicios de IA y
  proveedores tecnológicos que pueden estar en otros países, bajo medidas de seguridad, y cita la política del ISP (`politica_privacidad_url`)
  o, si no la publicó, invita a solicitarla. **Falta** el contrato/base legal con esos proveedores: el texto informa, no sustituye.
- **pgvector:** la búsqueda hace `SET LOCAL hnsw.iterative_scan = strict_order` (en un savepoint, dentro de la transacción de la consulta). Sin esto,
  el índice HNSW devuelve sus 40 vecinos más cercanos de todos los ISP y recién después filtra por `tenant_id`; un ISP chico recibía cero
  resultados. `tests/conocimiento/test_aislamiento_vectorial.py` fuerza el índice y demuestra ambos comportamientos.
  `tests/test_aislamiento_integral.py` cruza ISPs con los mismos ids de usuario, sesión y teléfono en búsqueda, asistente A1 y bandeja de humano.

## Endurecimiento — lote 3 (cola, voz, plantillas, inyección)

- **Cola sin bloqueo de cabecera** (`cola/redis.py`): un mensaje que falla ya no vuelve al frente de la partición. Va a `diferidos:p` (zset con la hora del
  próximo intento; retroceso exponencial `COLA_RETROCESO_S`·2ⁿ, máx. 5 min) y su cliente queda *en espera*: sus mensajes siguientes se apartan detrás del que
  falló (para no desordenarlos) y los demás clientes de la partición siguen fluyendo. Al vencer el plazo se promueve **un solo mensaje por cliente** a la vez
  (si se promovieran todos y el primero volviera a fallar, los demás ya habrían pasado delante). Tras `COLA_MAX_INTENTOS` el mensaje muere y su cliente continúa.
  Los diferidos viven en Redis: sobreviven a la caída de un worker. `GET /admin/cola` muestra `diferidos`. No hizo falta un lock por contacto: la partición
  ya serializa a cada cliente.
- **Voz** (`orquestador/audio.py`): con `ffmpeg` (instalado en la imagen), todo audio que no sea WAV/MP3 (AMR, AAC, 3GPP, OGG, MP4…) se convierte a WAV mono 16 kHz
  antes de Whisper. `ffmpeg` corre sin red ni archivos locales (`-protocol_whitelist pipe`), con tope de 5 min de audio y 30 s de ejecución. Sin ffmpeg solo
  pasa lo que el proveedor acepta y el resto se rechaza («escríbamelo»).
- **Plantillas HSM** (`enviar_plantilla`): `POST /erp/eventos` de un pago aprobado o rechazado, con la ventana de 24 h vencida, usa la plantilla del ISP
  (`plantilla_pago_aprobado` / `plantilla_pago_rechazado` / `plantilla_idioma`, por `PATCH /admin/tenants`) y el resultado queda `notificado_plantilla`. Convención
  de la plantilla en Meta: aprobado → `{{1}}` = monto; rechazado → `{{1}}` = motivo. Sin plantilla configurada sigue siendo `sin_ventana`. Si el cliente nunca
  escribió (`sin_contacto`) no se le envía nada: no hay constancia de que aceptara que le escribamos.
- **Asistente A1 y texto de terceros** (`gateway/externos.py`): lo que escribió un cliente o un documento (resúmenes de tickets, mensajes de WhatsApp, nombres,
  direcciones, motivos de rechazo, pasajes de documentos) llega al modelo entre `<datos_externos_no_confiables>…</datos_externos_no_confiables>`; cualquier intento de
  abrir o cerrar la etiqueta desde dentro del texto se reemplaza por `[etiqueta eliminada]`, y el prompt prohíbe obedecer lo que esté ahí. Nuevas herramientas del asistente
  (permiso `clientes.leer`): `ticket_por_numero` y `conversacion_cliente`. Solo aplica al asistente interno.

## Deuda conocida

| Tema | Situación | Se resuelve en |
|---|---|---|
| País y duración de cita por tenant | `tenants.zona_horaria` y `tenants.pais` existen y gobiernan «hoy» de los comprobantes y el horario de los seguimientos. Siguen globales: `PAIS_TELEFONO` (normalización de teléfonos), `DURACION_CITA_MIN` y el calendario/iCal del tenant Fuyu (`TZ_NEGOCIO`) | antes del primer ISP fuera de Ecuador |
| Búsqueda vectorial con filtro | Resuelto con `hnsw.iterative_scan = strict_order` (pgvector ≥ 0.8; en versiones anteriores se sigue sin él y se avisa en el log). Con millones de fragmentos habría que evaluar índices parciales por ISP | monitorear |
| Filtro por tenant manual | Cada consulta debe incluir `tenant_id`; la defensa es el test de aislamiento. Evaluar Row Level Security en Postgres | P10 |
| Calendario dentro de `agentes/ventas` | Lo necesitarán ventas (instalaciones) y soporte (visitas); se extrae cuando el segundo agente lo use | P7/P9 |
| Contrato 1.0 sin validar con el ERP real | Nombres y campos pueden cambiar tras la revisión de Dani; el OpenAPI se regenera | P1b |
| Retención de `llamadas_herramienta` | Guarda argumentos (pueden incluir datos personales); falta política de purga | P10 |
| Lead de ventas | El orquestador no crea el `lead` ni usa la agenda de reuniones del tenant Fuyu; el flujo de ventas de ISP usa el ERP (prospecto/orden) | P9 |
| Antifraude de pagos | Compara el hash contra todos los comprobantes del ISP en Python (últimos 5000); con volumen hay que indexarlo (BK-tree o pg_trgm/bit_count). Sin conciliación bancaria (v2) | P10 |
| Avisos fuera de la ventana de 24 h | Resuelto para pagos aprobados/rechazados con plantilla HSM. Siguen en `sin_ventana`: `servicio.reactivado` y `ticket.cerrado` (faltan sus plantillas) y el seguimiento de ventas | P10 |
| Reintento de eventos fallidos | Un evento con resultado `error` no se reintenta (el ERP ya recibió 200) | P10 |
| Contrato 1.0 | Se agregó `GET /clientes/{id}`: avisar a Dani en la validación del contrato | P1b |
| Nombres de modelo por defecto | `gpt-4o-mini` / `gpt-4o` son valores por defecto a confirmar con la cuenta real (OpenAI/Azure) | antes del primer ISP |
| Langfuse sin probar contra un servidor real | Verificado solo el camino apagado y la configuración; falta una corrida con claves reales | antes del primer ISP |
| Migración 0003 irreversible | Restaurar desde respaldo para volver atrás | — |
| Rotación de `CLAVE_SECRETOS` | Cambiarla obliga a recargar los tokens de WhatsApp | P10 |

## Tenant Fuyu

Fuyu es el primer tenant (`slug: fuyu`, creado por la migración 0003): usa el módulo de ventas con agenda de reuniones comerciales. Sirve de caso real y de
demo comercial, y valida el aislamiento entre tenants cuando entre el primer ISP.

## Reglas de calidad

- Cada herramienta y cada módulo con tests, incluido el aislamiento entre tenants.
- Migraciones de Alembic para todo cambio de esquema; ninguna tabla sin `tenant_id` (lo verifica un test).
- Secretos solo por entorno; en `prod` la configuración incompleta impide arrancar.
- Retención limitada de audios e imágenes y consentimiento en el primer mensaje (Ley de Protección de Datos, Ecuador).
- Observabilidad (Langfuse) y costo por tenant antes de abrir el primer ISP a producción.
