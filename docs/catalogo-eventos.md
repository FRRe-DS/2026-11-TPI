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
| `viaje.finalizado` | Consume | M6 (Viajes) | Finalización de viaje para disparar el cierre/captura del cobro |
| `viaje.cancelado` | Consume | M6 (Viajes) / M9 (Reservas) | Cancelación de viaje para aplicar cargo o liberar autorización |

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

## 4. Detalle de Eventos Consumidos por M7 (Consumidor)

### 4.1 `viaje.finalizado`
- **Productor:** M6 (Gestión de Viajes).
- **Acción en M7:** Al recibir este evento, M7 utiliza la distancia y duración reales informadas para validar/calcular el importe definitivo y ejecutar la captura automática del pago previamente autorizado para `viaje_id`.
- **Payload esperado (`data`):**
```json
{
  "viaje_id": "viaje-1001",
  "cliente_id": "550e8400-e29b-41d4-a716-446655440000",
  "conductor_id": "770e8400-e29b-41d4-a716-446655440111",
  "tipo_vehiculo": "auto",
  "distancia_real_km": 10.5,
  "tiempo_real_min": 22.0,
  "finalizado_en": "2026-11-29T15:09:45Z"
}
```

### 4.2 `viaje.cancelado`
- **Productor:** M6 (Gestión de Viajes) / M9 (Reservas).
- **Acción en M7:** Si `aplica_cargo` es `true`, M7 registra el cargo fijo de cancelación vigente para el `tipo_vehiculo` (RF-7.4). Si `aplica_cargo` es `false`, libera la autorización pendiente sin penalidad.
- **Payload esperado (`data`):**
```json
{
  "viaje_id": "viaje-1001",
  "cliente_id": "550e8400-e29b-41d4-a716-446655440000",
  "tipo_vehiculo": "auto",
  "aplica_cargo": true,
  "motivo": "Cliente canceló luego de asignación",
  "cancelado_en": "2026-11-29T14:45:00Z"
}
```

---

## 5. Garantías de Entrega e Idempotencia

- **Deduplicación en consumidores:** Todo consumidor de eventos de M7 debe registrar el `event_id` procesado para garantizar idempotencia ante reentregas del broker (*at-least-once delivery*).
- **Correlación con operaciones financieras:** Los eventos emitidos por M7 propagan tanto `correlation_id` (`X-Request-Id`) como `idempotency_key` para permitir auditar el evento asíncrono contra la tabla `operaciones_financieras` de la base de datos `m7`.