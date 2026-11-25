# Resumen ejecutivo del contrato con el ERP (para validar con Dani)

**Para:** Dani (equipo ERP) · **Versión del contrato:** 1.0 · **Especificación completa:** [`contrato_erp.openapi.json`](contrato_erp.openapi.json)
(se genera del código con `python -m fuyu.erp.exportar`; un test falla si este archivo se desactualiza) · Detalle y ejemplos: [`CONTRATO_ERP.md`](CONTRATO_ERP.md).

Este documento reúne las **tres cosas que necesitamos que el ERP confirme o implemente**: (1) los endpoints que la plataforma consume,
(2) los eventos que el ERP debe enviarnos y cómo, y (3) los nombres exactos de permisos que esperamos del asistente interno.
Una implementación de referencia con datos de ejemplo está en el ERP simulado del repo (`uvicorn fuyu.erp.mock.app:app --port 9000`).

## 1. Convenciones que aplican a todo

| Tema | Regla |
|---|---|
| Autenticación | Header `X-API-Key`: **una clave por ISP**; el ERP resuelve el ISP a partir de ella |
| Idempotencia | Todos los `POST` llevan `Idempotency-Key`; repetirla debe devolver la respuesta original **sin crear otro registro** (los agentes reintentan ante cortes de red) |
| Errores | `{"detail": "..."}` con `401` clave inválida · `403` · `404` no existe · `409` duplicado/conflicto · `422` datos inválidos. La plataforma reintenta `GET` ante `429`/`5xx` (2 reintentos); un `POST` solo si lleva `Idempotency-Key` |
| Formatos | JSON UTF-8 · fechas `YYYY-MM-DD`, fecha-hora ISO 8601 con zona · dinero en USD con 2 decimales · teléfonos `593982892471` (sin `+` ni 0 inicial) |
| Tiempo de respuesta | La plataforma espera hasta **15 s** por llamada; el cliente está esperando por WhatsApp, conviene responder en < 2 s |

## 2. Endpoints que la plataforma consume del ERP

17 operaciones. «Quién» = el agente o proceso que la usa. **Los 16 primeros los consume la plataforma; `PATCH /pagos/{id}` lo usa cobranza dentro del ERP** (la plataforma nunca aprueba un pago).

| # | Método y ruta | Para qué | Quién | Notas |
|---|---|---|---|---|
| 1 | `GET /clientes?telefono=&cedula=&nombre=` | Identificar al cliente (por el teléfono del chat) | pagos, soporte, A1, validación de comprobantes | Al menos un filtro; máx. 10; tolera formato del teléfono; puede devolver homónimos |
| 2 | `GET /clientes/{cliente_id}` | Datos de un cliente (sobre todo `telefonos`) | avisos por eventos, A1 | **Nuevo en esta versión.** El evento solo trae `cliente_id`; con esto llegamos a su WhatsApp |
| 3 | `GET /clientes/{cliente_id}/estado-cuenta` | Deuda total, facturas pendientes, días de mora, último pago | pagos, soporte, A1, comprobantes (monto vs. deuda) | Fuente de verdad de los montos: el agente nunca los calcula |
| 4 | `GET /clientes/{cliente_id}/servicio` | Plan, estado (`activo`, `suspendido_por_deuda`, `suspendido_tecnico`, `cortado`), zona, IP, ONU, NAP | soporte, pagos, A1 | La zona se usa para detectar incidentes masivos |
| 5 | `GET /planes` | Planes vigentes con precio | ventas, A1 | La plataforma **rechaza** órdenes de planes que no estén aquí vigentes; `tipo: empresa` pasa a una persona |
| 6 | `GET /cobertura?latitud=&longitud=&sector=` | ¿Hay cobertura? NAP cercana, planes ofrecibles | ventas | Una NAP sin puertos libres no cuenta como cobertura |
| 7 | `GET /instalaciones/disponibilidad?zona=&desde=` | Ventanas de visita con técnico libre (máx. 8) | ventas | **Nuevo.** `zona` es la que devolvió `/cobertura` |
| 8 | `GET /pagos?banco=&nro_transaccion=&cliente_id=` | Detectar comprobantes duplicados; pagos de un cliente | pagos (antifraude), A1 | Se usa banco + nro. de transacción para el duplicado |
| 9 | `POST /pagos` | Registrar un pago reportado por WhatsApp | pagos | **Siempre nace `pendiente_validacion`.** `409` si ya existe banco + nro. de transacción. Trae `riesgo` (0–100), `validaciones` (JSON) y `hash_imagen` para que cobranza los vea |
| 10 | `PATCH /pagos/{pago_id}` | Aprobar o rechazar (**lo usa cobranza, no la plataforma**) | ERP | Al aprobar: aplica a las facturas más antiguas y reactiva el servicio si queda sin mora. De aquí salen los eventos de la sección 3 |
| 11 | `POST /tickets` | Crear ticket de soporte con el diagnóstico | soporte | Idempotente |
| 12 | `GET /tickets/{ticket_id}` | Estado de un ticket | soporte, A1 | La plataforma solo lo muestra al cliente dueño del ticket |
| 13 | `GET /incidentes?zona=` | Incidentes masivos activos en una zona | soporte | Con un incidente activo la plataforma **no** abre tickets técnicos duplicados |
| 14 | `POST /prospectos` | Alta del prospecto | ventas | Idempotente |
| 15 | `POST /ordenes-instalacion` | Orden de instalación (`pendiente`, o `agendada` si trae `fecha_visita`) | ventas | Idempotente. `409` si el horario ya fue tomado |
| 16 | `GET /usuarios/me` (header `Authorization: Bearer <JWT>`) | Quién es el usuario del ERP y qué puede hacer | A1 | Ver sección 4. Se consulta en **cada** pregunta del asistente |
| 17 | `POST /auditoria` | Traza de cada escritura de un agente | pagos, soporte, ventas | Mejor esfuerzo: si falla no se deshace la acción |

## 3. Eventos que el ERP debe enviar a la plataforma (webhook)

**`POST https://<plataforma>/erp/eventos`** — el ERP avisa; la plataforma le escribe al cliente por WhatsApp.

| Header | Valor |
|---|---|
| `X-API-Key` | La clave de API del ISP **en la plataforma** (la entrega el superadmin; sirve para saber de qué ISP es el evento) |
| `X-ERP-Signature` | `sha256=<hex>` = **HMAC-SHA256 del cuerpo crudo** (los bytes exactos que se envían) con el **secreto compartido del ISP**. Sin secreto configurado o con firma incorrecta: `401` |
| `Content-Type` | `application/json` |

```json
{
  "id": "evt-8841",
  "tipo": "pago.aprobado",
  "ocurrido": "2026-11-11T15:00:00Z",
  "cliente_id": 1,
  "datos": { "pago_id": 77, "monto": 35.0 }
}
```

```python
import hashlib, hmac
firma = "sha256=" + hmac.new(secreto.encode(), cuerpo_crudo, hashlib.sha256).hexdigest()
```

| `tipo` | `datos` que usamos | Qué hace la plataforma |
|---|---|---|
| `pago.aprobado` | `monto` (y `pago_id`) | Avisa «su pago de $X fue validado». Fuera de las 24 h de WhatsApp usa la plantilla del ISP (`{{1}}` = monto) |
| `pago.rechazado` | `motivo` (y `pago_id`) | Avisa que no se validó y por qué. Plantilla fuera de ventana (`{{1}}` = motivo) |
| `servicio.reactivado` | — | Avisa que el internet volvió. Suele ir justo después de `pago.aprobado` |
| `ticket.cerrado` | `ticket_id` | Avisa que el ticket fue resuelto |
| `incidente.resuelto` | `zona` | Sin `cliente_id` no se avisa a nadie (queda registrado) |

- **Reintentos:** si el ERP no recibe `200`, reintente con espera creciente **con el mismo `id`**; la plataforma deduplica (respuesta `{"status":"ok","duplicado":true}`).
- **Respuesta:** `200 {"status":"ok","resultado":"..."}` donde `resultado` ∈ `notificado`, `notificado_plantilla`, `sin_ventana`, `sin_contacto`, `sin_aviso`, `error` (informativo; el ERP no necesita actuar). `422` si el cuerpo no cumple el esquema.
- **Necesitamos de ustedes:** `cliente_id` en todo evento que deba avisarse al cliente, y que el secreto compartido sea distinto por ISP.
- **Sentido contrario (opcional):** si el ISP configura `traspaso_webhook_url`, la plataforma le envía un `POST` cuando una conversación pasa a una persona:
  `{"evento":"conversacion.traspaso","contacto_id":…,"telefono":"…","nombre":…,"motivo":"…","agente":…}` con `X-Fuyu-Signature: sha256=<HMAC con el mismo secreto>`.

## 4. Permisos (RBAC) que el Asistente Interno (A1) espera de `GET /usuarios/me`

Respuesta esperada: `{"id": 2, "nombre": "Lucía (cobranza)", "rol": "cobrador", "permisos": ["clientes.leer", "estado_cuenta.leer", …]}`.
El asistente **solo ve y ejecuta** las herramientas cuyo permiso aparece en `permisos`; sin él, ni siquiera se le ofrece al modelo. Es solo lectura.

| Permiso exacto | Habilita (herramienta del asistente) | Datos del ERP que expone |
|---|---|---|
| `clientes.leer` | `buscar_cliente` · `ticket_por_numero` · `conversacion_cliente` | Nombre, cédula, teléfonos, dirección y zona; tickets; y lo que el cliente conversó con el bot por WhatsApp |
| `estado_cuenta.leer` | `estado_cuenta_cliente` · `pagos_cliente` | Deuda, facturas, mora, pagos y su estado |
| `red.leer` | `servicio_cliente` | Plan, estado del servicio, IP, ONU y NAP |
| *(ninguno)* | `listar_planes` · `buscar_conocimiento` | Planes vigentes y documentos del ISP: cualquier usuario autenticado |

Los permisos `pagos.registrar`, `pagos.aprobar` y `reportes.leer` aparecen en el ERP simulado pero **la plataforma no los usa** (el asistente no escribe ni lee reportes).
Un `rol` es solo informativo (métricas por rol). Si en el ERP real se llaman distinto, basta decirnos el mapa de nombres: es una tabla en `fuyu/gateway/catalogo.py`.

## 5. Lo que necesitamos que nos confirmen

1. ¿Los 17 endpoints existen, con estos nombres y campos? Marcar los que faltan o cambian (todo cambio se refleja en el OpenAPI, no en el código de los agentes).
2. ¿`GET /usuarios/me` acepta el JWT del usuario y devuelve los permisos con los nombres de la sección 4? ¿Cómo se emite y cuánto dura ese JWT?
3. ¿Pueden firmar los eventos con HMAC-SHA256 (sección 3) y mandar `cliente_id` en cada uno?
4. ¿Cómo se calcula la disponibilidad de técnicos (`/instalaciones/disponibilidad`) y cómo se evita que dos ventas tomen el mismo horario (nosotros esperamos `409`)?
5. ¿`POST /pagos` puede guardar `riesgo`, `validaciones` y `hash_imagen` para mostrarlos en la bandeja de cobranza?
6. Un ISP de pruebas con su clave de API y un secreto de firma, para integrar contra el ERP real.
