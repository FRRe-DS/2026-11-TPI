# Catálogo de Eventos Común — M7 (Tarifas, Pagos y Liquidaciones)

Este documento define el contrato de comunicación asíncrona del microservicio **M7 (Grupo 11)** dentro del consorcio TPI 2026 (RNF-03.1). Establece los eventos que M7 publica hacia otros módulos (principalmente M8 y M6) y los eventos externos que consume.

## 1. Formato Estándar de Mensajes (Envelope)

Todos los eventos emitidos y consumidos por M7 se serializan en **JSON (`application/json`)**, utilizan nomenclatura **`snake_case`**, valores enumerados en **minúsculas**, fechas en formato **ISO 8601 (UTC)** e importes expresados en pesos argentinos (**`ARS`**) con hasta dos decimales y punto (`.`) como separador decimal.

Cada mensaje debe respetar la siguiente envoltura estándar:

```json
{
  "event_id": "550e8400-e29b-41d4-a716-446655440000",
  "event_type": "pago.capturado",
  "event_version": "1.0",
  "occurred_at": "2026-11-29T15:00:00Z",
  "source": "m7-tarifas-pagos-liquidaciones",
  "correlation_id": "req-987654321",
  "idempotency_key": "cap-550e8400-e29b-41d4-a716-446655440000",
  "data": {}
}


### Descripción de campos del Envelope

| Campo | Tipo | Obligatorio | Descripción |
| :--- | :--- | :---: | :--- |
| `event_id` | `string` (UUIDv4) | Sí | Identificador único del evento para deduplicación en consumidores. |
| `event_type` | `string` | Sí | Nombre canónico del evento en formato `<dominio>.<accion>` (ej. `pago.capturado`). |
| `event_version` | `string` | Sí | Versión del esquema del payload (`"1.0"`). |
| `occurred_at` | `string` (ISO 8601) | Sí | Fecha y hora UTC en la que ocurrió el evento de negocio. |
| `source` | `string` | Sí | Microservicio emisor del evento (para M7: `m7-tarifas-pagos-liquidaciones`). |
| `correlation_id` | `string` | Sí | Propagación del encabezado `X-Request-Id` (1 a 128 caracteres) para trazabilidad distribuida (RNF-14). |
| `idempotency_key` | `string` | Condicional | Clave de idempotencia de la operación financiera original (obligatoria en eventos emitidos por M7 que mueven dinero, RF-7.6). |
| `data` | `object` | Sí | Carga útil (*payload*) específica de cada evento. Nunca incluye datos sensibles de tarjetas (RNF-19). |



## 2. Resumen de Eventos

| Evento | Rol de M7 | Módulo Contraparte | Disparador / Acción |
| :--- | :--- | :--- | :--- |
| `pago.autorizado` | Emite | M6 (Viajes), M8 (Notificaciones) | Ejecución exitosa de `POST /pagos/autorizar` |
| `pago.capturado` | Emite | M8 (Comprobantes PDF - RF-8.4), M6 | Ejecución exitosa de `POST /pagos/capturar` |
| `pago.fallido` | Emite | M6 (Viajes), M8 (Notificaciones) | Rechazo en `POST /pagos/autorizar` o `POST /pagos/capturar` |
| `cargo_cancelacion.registrado` | Emite | M8 (Notificaciones / Comprobantes), M6 | Ejecución exitosa de `POST /pagos/cancelar` |
| `pago.reintegrado` | Emite | M8 (Notificaciones / Comprobantes) | Ejecución exitosa de `POST /pagos/reintegrar` (total o parcial) |
| `liquidacion.generada` | Emite | M8 (Notificaciones a conductores) | Ejecución exitosa de `POST /liquidaciones` |
| `viaje.finalizado` / `TripCompleted` (`trip.completed`) | Consume | M6 (Viajes) | Finalización de viaje (`closure.distanceKm`, `closure.durationSeconds`) para calcular tarifa final y registrar pago |
| `viaje.cancelado` / `TripCancelled` (`trip.cancelled`) | Consume | M6 (Viajes) / M9 (Reservas) | Cancelación de viaje; M7 evalúa regla RF-7.4 (`cancelledBy`, `previousState`, `reason`, `secondsSinceCreation`) |
| `viaje.creado` / `TripCreated` (`trip.created`) | Consume | M6 (Viajes) | Guarda `vehicleType` y `reservationId` por `tripId` para correlacionar eventuales `TripCancelled` |

---

## 3. Detalle de Eventos Emitidos por M7 (Productor)

### 3.1 `pago.autorizado`
- **Descripción:** Se publica cuando M7 reserva/autoriza exitosamente el monto estimado antes o al inicio del viaje (RF-7.3).
- **Consumidores esperados:** M6 (para confirmar habilitación financiera del viaje) y M8 (notificación al cliente).
- **Disparador:** `POST /pagos/autorizar` con resultado `ok`.
- **Payload (`data`):**
```json
{
  "pago_id": "54fcdf30-560d-44d4-a4e9-8ba5b7efa33b",
  "viaje_id": "viaje-1001",
  "cliente_id": "550e8400-e29b-41d4-a716-446655440000",
  "conductor_id": "770e8400-e29b-41d4-a716-446655440111",
  "medio_pago_id": "990e8400-e29b-41d4-a716-446655440222",
  "tipo_vehiculo": "auto",
  "monto_estimado": 3000.0,
  "moneda": "ARS",
  "estado": "autorizado"
}
```

### 3.2 `pago.capturado`
- **Descripción:** Se publica cuando se confirma el cobro definitivo al finalizar el viaje (RF-7.3).
- **Consumidores esperados:** M8 (para emitir el comprobante de pago en PDF según RF-8.4 y notificar al cliente) y M6.
- **Disparador:** `POST /pagos/capturar` con resultado `ok`.
- **Payload (`data`):**
```json
{
  "pago_id": "54fcdf30-560d-44d4-a4e9-8ba5b7efa33b",
  "viaje_id": "viaje-1001",
  "cliente_id": "550e8400-e29b-41d4-a716-446655440000",
  "conductor_id": "770e8400-e29b-41d4-a716-446655440111",
  "tipo_vehiculo": "auto",
  "monto_estimado": 3000.0,
  "monto_final": 3200.0,
  "comision_pct": 15.0,
  "moneda": "ARS",
  "estado": "capturado",
  "capturado_en": "2026-11-29T15:10:00Z"
}
```

### 3.3 `pago.fallido`
- **Descripción:** Se publica cuando la autorización o captura del pago resulta rechazada.
- **Consumidores esperados:** M6 (para gestionar deuda o bloqueo de viaje) y M8 (para alertar al cliente).
- **Disparador:** `POST /pagos/autorizar` o `POST /pagos/capturar` con resultado `rechazado`.
- **Payload (`data`):**
```json
{
  "pago_id": "54fcdf30-560d-44d4-a4e9-8ba5b7efa33b",
  "viaje_id": "viaje-1001",
  "cliente_id": "550e8400-e29b-41d4-a716-446655440000",
  "operacion": "autorizacion",
  "monto": 3000.0,
  "moneda": "ARS",
  "estado": "rechazado",
  "motivo": "Fondos insuficientes o medio de pago rechazado"
}
```

### 3.4 `cargo_cancelacion.registrado`
- **Descripción:** Se publica cuando se aplica el cargo fijo por penalidad de cancelación según los parámetros activos del tipo de vehículo (RF-7.4).
- **Consumidores esperados:** M8 (para generar comprobante del cargo y notificar al cliente) y M6.
- **Disparador:** `POST /pagos/cancelar`.
- **Payload (`data`):**
```json
{
  "pago_id": "54fcdf30-560d-44d4-a4e9-8ba5b7efa33b",
  "viaje_id": "viaje-1001",
  "cliente_id": "550e8400-e29b-41d4-a716-446655440000",
  "tipo_vehiculo": "auto",
  "cargo": 400.0,
  "moneda": "ARS",
  "estado": "cancelado_con_cargo",
  "motivo": "Cliente canceló luego de asignación"
}
```

### 3.5 `pago.reintegrado`
- **Descripción:** Se publica al registrar un reintegro total o parcial sobre un pago capturado o cancelado con cargo (RF-7.5).
- **Consumidores esperados:** M8 (para emitir nota/comprobante de devolución y notificar al cliente).
- **Disparador:** `POST /pagos/reintegrar`.
- **Payload (`data`):**
```json
{
  "pago_id": "54fcdf30-560d-44d4-a4e9-8ba5b7efa33b",
  "viaje_id": "viaje-1001",
  "cliente_id": "550e8400-e29b-41d4-a716-446655440000",
  "monto_reintegrado": 500.0,
  "monto_final": 3200.0,
  "moneda": "ARS",
  "estado": "reintegrado_parcial",
  "motivo": "Ajuste por error de tarifa"
}
```

### 3.6 `liquidacion.generada`
- **Descripción:** Se publica cuando se liquida un período de haberes para un conductor (RF-7.8).
- **Consumidores esperados:** M8 (para enviar el resumen de liquidación al conductor).
- **Disparador:** `POST /liquidaciones`.
- **Payload (`data`):**
```json
{
  "liquidacion_id": "880e8400-e29b-41d4-a716-446655440333",
  "conductor_id": "770e8400-e29b-41d4-a716-446655440111",
  "desde": "2026-11-01T00:00:00Z",
  "hasta": "2026-11-15T23:59:59Z",
  "cantidad_viajes": 5,
  "bruto": 15000.0,
  "comision": 2250.0,
  "neto": 12750.0,
  "moneda": "ARS",
  "estado": "pendiente"
}
```

---

## 4. Detalle de Eventos Consumidos por M7 (Consumidor RabbitMQ — Integración M6)

El worker `backend/app/core/rabbitmq_consumer.py` (servicio `consumidor_m6` en `docker-compose.yaml`) declara y enlaza la cola propia duradera **`m7.trips`** (`RABBITMQ_M6_QUEUE`) al exchange `topic` duradero **`m6.events`** (`RABBITMQ_M6_EXCHANGE`, configurable por entorno por si el consorcio unifica en `movilidad.eventos`), con las routing keys:
`trip.created`, `trip.completed`, `trip.cancelled` (además de compatibilidad con `viaje.finalizado` y `viaje.cancelado`).

### 4.1 `TripCreated` (`trip.created`)
- **Productor:** M6 (Gestión de Viajes).
- **Acción en M7:** Persiste el contexto mínimo (`tripId` → `vehicleType`, `reservationId`, `clientId`, `driverId`) para enriquecer un posterior `TripCancelled` (que no incluye `vehicleType` ni `reservationId`).

### 4.2 `TripCompleted` (`trip.completed`) / `viaje.finalizado`
- **Productor:** M6 (Gestión de Viajes).
- **Acción en M7:** Lee `tripId` desde la raíz del envelope, convierte `closure.durationSeconds / 60.0` (sin redondeo prematuro), calcula y persiste la tarifa final (`POST /api/v1/tarifas/viajes/{viaje_id}/tarifa-final`) y registra el pago con `metodo` resuelto automáticamente según contrato v1.1.0 (medio predeterminado del cliente o `efectivo`, dado que M6 no envía `paymentMethod`).
- **Ejemplo real acordado con M6:**
```json
{
  "eventId": "a1b2c3d4-1111-4222-8333-444455556666",
  "eventType": "TripCompleted",
  "eventVersion": 1,
  "occurredAt": "2026-12-01T15:22:00.000Z",
  "tripId": "7b0e3a8e-4f7c-4d1a-9a52-1f0c2f9d6b11",
  "correlationId": "corr-12345",
  "payload": {
    "clientId": "3f1b2c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
    "driverId": "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d",
    "vehicleId": "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5e",
    "vehicleType": "AUTO",
    "closure": {
      "distanceKm": 6.4,
      "durationSeconds": 900,
      "finalLatitude": -27.46,
      "finalLongitude": -58.98
    },
    "startedAt": "2026-12-01T15:07:00.000Z",
    "completedAt": "2026-12-01T15:22:00.000Z",
    "durationMinutes": 15
  }
}
```

### 4.3 `TripCancelled` (`trip.cancelled`) / `viaje.cancelado`
- **Productor:** M6 (Gestión de Viajes) / M9 (Reservas).
- **Regla de negocio RF-7.4 en M7:** Como M6 no informa si aplica penalidad, M7 evalúa:
  - **Aplica cargo:** `reason == CLIENT_NO_SHOW`, o bien `cancelledBy == CLIENT` con `previousState` en `DRIVER_ARRIVED`/`IN_PROGRESS` (salvo motivos exentos), o con `previousState == PENDING_ARRIVAL` cuando `reason != EXCESSIVE_DELAY` y `secondsSinceCreation >= CARGO_CANCELACION_GRACIA_SEGUNDOS` (default `300s`).
  - **Sin cargo:** motivos ajenos al cliente (`DRIVER_NO_SHOW`, `VEHICLE_PROBLEM`, `ORIGIN_UNREACHABLE`, `SECURITY_INCIDENT`, `ADMINISTRATIVE_BLOCK`), cancelaciones de `DRIVER`/`OPERATOR` (salvo `CLIENT_NO_SHOW`), o cancelación temprana del cliente dentro del período de gracia.
  - Si corresponde cargo, recupera `vehicleType` y `reservationId` del `TripCreated` previo y registra el cargo fijo (contrato v1.1.0: usa tarjeta/billetera del cliente o queda `pendiente` sin método hasta que registre una).
- **Ejemplo real acordado con M6:**
```json
{
  "eventId": "b2c3d4e5-2222-4333-8444-555566667777",
  "eventType": "TripCancelled",
  "eventVersion": 1,
  "occurredAt": "2026-12-01T15:10:00.000Z",
  "tripId": "7b0e3a8e-4f7c-4d1a-9a52-1f0c2f9d6b11",
  "correlationId": "corr-67890",
  "payload": {
    "requestId": "0c6a4f0e-8f43-4d3b-a3b7-6a1f2c8e9d10",
    "clientId": "3f1b2c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
    "driverId": "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d",
    "cancelledBy": "CLIENT",
    "reason": "EXCESSIVE_DELAY",
    "previousState": "DRIVER_ARRIVED",
    "requiresRedispatch": false,
    "secondsSinceCreation": 480
  }
}
```

---

## 5. Garantías de Entrega e Idempotencia

- **Deduplicación en consumidores:** Todo consumidor de eventos de M7 debe registrar el `event_id` procesado para garantizar idempotencia ante reentregas del broker (*at-least-once delivery*).
- **Correlación con operaciones financieras:** Los eventos emitidos por M7 propagan tanto `correlation_id` (`X-Request-Id`) como `idempotency_key` para permitir auditar el evento asíncrono contra la tabla `operaciones_financieras` de la base de datos `m7`.