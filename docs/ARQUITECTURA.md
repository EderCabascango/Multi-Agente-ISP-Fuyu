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
  cliente y el OpenAPI que se entrega a Dani (`docs/contrato-erp.openapi.json`). Un test falla si el archivo
  publicado no coincide con el código.
- `ClienteErp` es la única forma de leer datos del ISP. GET con reintentos; POST con `Idempotency-Key` (un reintento
  nunca duplica un pago, ticket u orden); `PATCH` de decisión de pago sin reintentos.
- Errores tipados (`ErpNoEncontrado`, `ErpConflicto`, `ErpDatosInvalidos`, `ErpNoAutorizado`, `ErpNoDisponible`) para
  que cada agente decida qué decirle al cliente.
- La url y la clave del ERP de cada ISP viven en su tenant (clave cifrada). Sin configurar, `erp_de_tenant` falla
  con un error explícito, no con datos inventados.
- El webhook ERP → plataforma (`POST /erp/eventos`, firmado con HMAC) está **definido** en el contrato y se
  implementa con el agente de pagos (P4).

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
- **Router:** el modelo pequeño devuelve `{intencion, confianza, enojo}`. Va a humano si la intención es `humano`, hay
  enojo, la confianza es menor que `LLM_CONFIANZA_MINIMA` o la respuesta no es un JSON válido. `deuda` y `pago` van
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

## Deuda conocida

| Tema | Situación | Se resuelve en |
|---|---|---|
| Zona horaria, país y duración de cita | Siguen siendo globales (`TZ_NEGOCIO`, `PAIS_TELEFONO`, `DURACION_CITA_MIN`); deben ser por tenant | P0b (antes del primer ISP fuera de Ecuador) |
| Filtro por tenant manual | Cada consulta debe incluir `tenant_id`; la defensa es el test de aislamiento. Evaluar Row Level Security en Postgres | P10 |
| Calendario dentro de `agentes/ventas` | Lo necesitarán ventas (instalaciones) y soporte (visitas); se extrae cuando el segundo agente lo use | P7/P9 |
| Contrato 1.0 sin validar con el ERP real | Nombres y campos pueden cambiar tras la revisión de Dani; el OpenAPI se regenera | P1b |
| Retención de `llamadas_herramienta` | Guarda argumentos (pueden incluir datos personales); falta política de purga | P10 |
| Lead de ventas | El orquestador no crea el `lead` ni usa la agenda de reuniones del tenant Fuyu; el flujo de ventas de ISP usa el ERP (prospecto/orden) | P9 |
| Pagos sin comprobante | El agente registra pagos por texto con riesgo fijo 50; la imagen, el hash y las validaciones antifraude llegan con P4/P5 | P4 |
| Traspaso sin aviso al personal | La bandeja es un endpoint; falta notificar (WhatsApp/ERP) cuando entra una conversación | P10 |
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
