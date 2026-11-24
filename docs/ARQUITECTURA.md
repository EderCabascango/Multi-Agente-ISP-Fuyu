# Arquitectura de la plataforma

Fuente: [Fuyu_Arquitectura_Agentes_IA_ERP_ISP.pdf](Fuyu_Arquitectura_Agentes_IA_ERP_ISP.pdf). Este documento
recoge las decisiones de implementación y se actualiza con cada fase.

## Principios

1. **Datos exactos por herramientas, nunca por RAG.** Saldos, facturas, estado de servicio y pagos se
   consultan al ERP vía Tool Gateway. El RAG solo responde políticas, planes y procedimientos.
2. **El ERP es el único dueño de sus datos.** Los agentes no acceden a su base; usan su API REST.
3. **Módulos enchufables.** Cada agente es un paquete en `fuyu/agentes/<nombre>` que expone un `ModuloAgente`.
   El ISP habilita los que contrata con `AGENTES_HABILITADOS`.
4. **Mínimo privilegio.** Cada agente solo recibe las herramientas que necesita (P2).
5. **Multi-tenant desde el modelo de datos.** `tenant_id` en toda tabla, vector y log (P0).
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

## Estado y deuda conocida tras la reorganización

| Tema | Situación | Se resuelve en |
|---|---|---|
| `Mensaje` referencia `leads.id` | El canal depende del modelo de ventas. Debe referenciar un **Contacto** genérico | P0 |
| Sin `tenant_id` | Una sola base de datos y credenciales de WhatsApp globales (variables de entorno) | P0 |
| Calendario dentro de `agentes/ventas` | Lo necesitarán ventas (instalaciones) y soporte (visitas); se extrae a servicio compartido cuando el segundo agente lo use | P7/P9 |
| Agente = eco | El orquestador reemplaza `AgenteEco` | P3 |
| `ADMIN_API_KEY` única | Pasa a API key por tenant | P0 |

## Tenant Fuyu

Fuyu es el primer tenant: usa el módulo de ventas con agenda de reuniones comerciales. Sirve de caso real y de
demo comercial, y valida el aislamiento entre tenants cuando entre el primer ISP.

## Reglas de calidad

- Cada herramienta y cada módulo con tests; en P0 se agrega un test de aislamiento entre tenants.
- Migraciones de Alembic para todo cambio de esquema; ninguna tabla sin `tenant_id` desde P0.
- Secretos solo por entorno; en `prod` la configuración incompleta impide arrancar.
- Retención limitada de audios e imágenes y consentimiento en el primer mensaje (Ley de Protección de Datos, Ecuador).
- Observabilidad (Langfuse) y costo por tenant antes de abrir el primer ISP a producción.
