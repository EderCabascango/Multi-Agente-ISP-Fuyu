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

## Deuda conocida

| Tema | Situación | Se resuelve en |
|---|---|---|
| Zona horaria, país y duración de cita | Siguen siendo globales (`TZ_NEGOCIO`, `PAIS_TELEFONO`, `DURACION_CITA_MIN`); deben ser por tenant | P0b (antes del primer ISP fuera de Ecuador) |
| Filtro por tenant manual | Cada consulta debe incluir `tenant_id`; la defensa es el test de aislamiento. Evaluar Row Level Security en Postgres | P10 |
| Calendario dentro de `agentes/ventas` | Lo necesitarán ventas (instalaciones) y soporte (visitas); se extrae cuando el segundo agente lo use | P7/P9 |
| Contrato 1.0 sin validar con el ERP real | Nombres y campos pueden cambiar tras la revisión de Dani; el OpenAPI se regenera | P1b |
| Agente = eco | El orquestador reemplaza `AgenteEco`; el lead de ventas se crea desde el agente, no al llegar el mensaje | P3 |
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
