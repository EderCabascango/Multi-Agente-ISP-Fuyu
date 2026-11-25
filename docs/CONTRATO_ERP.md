# Contrato de integración ERP ↔ agentes de IA

**Para:** Dani (equipo ERP) · **De:** Wladimir Cabascango · **Versión:** 1.0 (borrador para revisión)

Este documento fija lo que el ERP debe exponer para que los agentes (A1 asistente interno, A2 soporte y pagos,
A3 ventas) funcionen. Es la concreción de la tabla §2.3 del documento técnico de arquitectura.

- **Especificación formal:** [`contrato-erp.openapi.json`](contrato-erp.openapi.json) (OpenAPI 3.1; se puede abrir
  en Swagger Editor o importar en Postman). Se genera del código, así que no se desactualiza.
- **Implementación de referencia:** el ERP simulado de este repo implementa cada endpoint con datos de ejemplo.
  Sirve para ver las respuestas exactas y como casos de prueba:
  `uvicorn fuyu.erp.mock.app:app --port 9000` → http://127.0.0.1:9000/docs (clave `erp-mock-clave`).

## Principios

1. **Los agentes nunca tocan la base del ERP.** Esta API es el único acceso. Saldos, facturas y estados se leen
   siempre de aquí, nunca se infieren.
2. **El ERP manda.** Un agente puede *proponer* (un pago pendiente de validación, una orden pendiente), pero
   nunca aprueba pagos ni cambia el estado de un servicio: eso lo hace personal desde el ERP.
3. **Todo queda trazado** (`POST /auditoria`).

## Convenciones

| Tema | Regla |
|---|---|
| Autenticación | Header `X-API-Key`. **Una clave por ISP**; el ERP resuelve el ISP (tenant) a partir de ella. Cada ISP tiene su propia clave |
| Formato | JSON, UTF-8. Textos en español |
| Fechas | `date` = `YYYY-MM-DD`; `datetime` = ISO 8601 con zona (`2026-11-11T15:00:00Z`) |
| Dinero | USD, número con 2 decimales (`35.00`) |
| Teléfonos | Formato WhatsApp: `593982892471` (sin `+` ni 0 inicial). Un cliente puede tener varios |
| Idempotencia | Todos los `POST` aceptan `Idempotency-Key`. Repetir la misma clave devuelve la respuesta original sin crear otro registro. Los agentes reintentan ante cortes de red, así que **es obligatorio respetarlo** |
| Errores | `{"detail": "mensaje"}` con `401` (clave), `404` (no existe), `409` (duplicado/conflicto), `422` (datos inválidos). `5xx` se reintenta |
| Listas | Máximo 10 clientes por búsqueda; el agente pide más datos si hay varios |

## Endpoints

La columna **Fase** indica cuándo los necesitamos (ver plan de implementación). Los de fase 1 son lo más urgente.

| Método y ruta | Para qué | Agente | Fase |
|---|---|---|---|
| `GET /clientes?telefono=&cedula=&nombre=` | Identificar al cliente. Al menos un filtro; puede devolver homónimos | todos | 1 |
| `GET /clientes/{id}` | Datos de un cliente (teléfonos, zona): para avisarle por WhatsApp cuando llega un evento | A2 | 4 |
| `GET /clientes/{id}/estado-cuenta` | Deuda total, facturas pendientes, días de mora, último pago | A1, A2 | 1 |
| `GET /clientes/{id}/servicio` | Plan, estado (`activo`, `suspendido_por_deuda`, `suspendido_tecnico`, `cortado`), IP, ONU, NAP | A1, A2 | 1 |
| `GET /pagos?banco=&nro_transaccion=&cliente_id=` | Detectar comprobantes duplicados | A2 | 1 |
| `POST /pagos` | Registrar un pago reportado. **Siempre** nace `pendiente_validacion`. `409` si ya existe (banco + nro. de transacción) | A2 | 1 |
| `PATCH /pagos/{id}` | Aprobar o rechazar (lo usa cobranza desde el ERP). Al aprobar: aplica a las facturas más antiguas y, si queda al día, reactiva el servicio | ERP | 1 |
| `POST /tickets` · `GET /tickets/{id}` | Crear y consultar tickets de soporte | A2 | 2 |
| `GET /incidentes?zona=` | Incidentes masivos activos (para no duplicar tickets) | A2 | 2 |
| `GET /usuarios/me` | Usuario y **permisos** del JWT recibido en `Authorization: Bearer` | A1 | 3 |
| `POST /auditoria` | Registrar toda acción de un agente | todos | 1 |
| `GET /planes` | Planes **vigentes** | A3, A1 | 4 |
| `GET /cobertura?latitud=&longitud=` o `?sector=` | ¿Hay cobertura? NAP más cercana **con puertos libres**, distancia, planes ofrecibles | A3 | 4 |
| `GET /instalaciones/disponibilidad?zona=&desde=` | Ventanas de visita con técnico libre (máx. 8) para agendar la instalación al cerrar la venta | A3 | 9 |
| `POST /prospectos` · `POST /ordenes-instalacion` | Alta del prospecto y orden de instalación (`pendiente`, o `agendada` si trae fecha de visita) | A3 | 4 |

Detalles que importan:

- **`dias_mora`**: días desde el vencimiento de la factura impaga más antigua; `0` si está al día.
- **Antifraude**: el agente calcula un `riesgo` (0-100) y guarda en `validaciones` el resultado de cada chequeo;
  el ERP solo los almacena y los muestra en la bandeja de cobranza. `hash_imagen` es el hash perceptual del comprobante.
- **Pago parcial**: se aplica a las facturas más antiguas; el servicio se reactiva solo si queda sin mora.
- **Cobertura**: una NAP sin puertos libres no cuenta como cobertura.

## Eventos del ERP hacia la plataforma (webhook)

Para avisar al cliente por WhatsApp (pago aprobado, ticket resuelto…) el ERP **envía** un evento a la plataforma.
La plataforma lo recibe en `POST {plataforma}/erp/eventos`, con el header `X-API-Key` (la clave de API del ISP en la plataforma, para saber de qué ISP es) y la firma de abajo.

```json
{
  "id": "evt-8841",
  "tipo": "pago.aprobado",
  "ocurrido": "2026-11-11T15:00:00Z",
  "cliente_id": 1,
  "datos": { "pago_id": 77, "monto": 35.0 }
}
```

- Tipos: `pago.aprobado`, `pago.rechazado`, `ticket.cerrado`, `servicio.reactivado`, `incidente.resuelto`.
- **Firma:** header `X-ERP-Signature: sha256=<HMAC-SHA256 del cuerpo crudo con el secreto compartido del ISP>`.
- **Secreto compartido:** lo define el ISP y lo registra la plataforma (`erp_webhook_secreto` en `PATCH /admin/tenants/{id}`); sin él, los eventos se rechazan.
- **Reenvíos:** si no recibe `200`, reintente con backoff; el `id` es el mismo, la plataforma deduplica.
- Un evento `pago.aprobado` que deja al cliente al día suele ir seguido de `servicio.reactivado`.

## Lo que necesitamos de ustedes

1. Revisar el contrato y marcar qué ya existe, qué cambia de nombre y qué falta (todo cambio se refleja en el OpenAPI).
2. Las respuestas a las preguntas abiertas del documento técnico (§10), sobre todo:
   - ¿Qué stack y base de datos usa el ERP? ¿Ya expone API REST?
   - ¿Cómo se manejan hoy roles, permisos y multi-tenant?
   - ¿Existe un módulo de pagos con estados (pendiente/aprobado/rechazado) y bandeja de cobranza?
   - ¿Hay tickets con asignación de técnicos? ¿Se registra cobertura por zona/caja NAP?
3. Un ISP de pruebas con su clave de API para integrar contra el ERP real.
4. Dónde se desplegará el piloto y qué presupuesto de infraestructura hay.
