# 📋 Requerimientos Funcionales - M7: Tarifas, Pagos y Liquidaciones

| ID | Requerimiento | Estado | Descripción Funcional | Endpoints Asociados (`/api/v1/...`) |
| :--- | :--- | :---: | :--- | :--- |
| **RF-7.1** | **Estimación de tarifa y reglas** | ✅ Implementado | El sistema deberá calcular una estimación y tarifa final basada en tipo de vehículo, distancia, tiempo y reglas configurables. | `POST /api/v1/tarifas/estimaciones`<br>`POST /api/v1/tarifas/viajes/{viaje_id}/tarifa-final`<br>`GET /api/v1/tarifas/reglas` · `POST /api/v1/tarifas/reglas`<br>`PUT/PATCH/DELETE /api/v1/tarifas/reglas/{regla_id}` |
| **RF-7.2** | **Método de pago** | ✅ Implementado | El cliente deberá poder registrar, consultar, marcar como predeterminado o dar de baja un medio de pago permitido (tarjeta, billetera virtual, efectivo). | `POST /api/v1/medios-pago`<br>`GET /api/v1/medios-pago`<br>`GET/PATCH/DELETE /api/v1/medios-pago/{medio_pago_id}` |
| **RF-7.3** | **Autorización y captura (cobro)** | ✅ Implementado | El sistema deberá gestionar la autorización, captura y confirmación del pago (incluyendo webhooks de pasarela) conforme al estado del viaje. | `POST /api/v1/pagos`<br>`GET /api/v1/pagos`<br>`POST /api/v1/pagos/webhooks/pasarela` |
| **RF-7.4** | **Cargo de cancelación** | ✅ Implementado | El sistema deberá calcular y registrar un cargo de cancelación cuando las reglas lo indiquen. | `POST /api/v1/cargos-cancelacion`<br>`GET /api/v1/cargos-cancelacion` |
| **RF-7.5** | **Reintegro / Reembolso** | ✅ Implementado | El sistema deberá registrar un reintegro total o parcial ante una cancelación o ajuste válido posterior al cobro. | `POST /api/v1/pagos/{pago_id}/reembolsos` |
| **RF-7.6** | **Idempotencia de pago** | ✅ Implementado | La repetición de una misma orden de cobro, reembolso, cargo o liquidación no deberá generar operaciones financieras duplicadas mediante el header `Idempotency-Key`. | En todas las operaciones de escritura de pagos, reembolsos, cargos y liquidaciones |
| **RF-7.7** | **Historial financiero** | ✅ Implementado | El sistema deberá conservar la trazabilidad de autorizaciones, capturas, rechazos, cargos y reintegros. | `GET /api/v1/pagos/{pago_id}`<br>`GET /api/v1/pagos/{pago_id}/movimientos` |
| **RF-7.8** | **Liquidación al conductor** | ✅ Implementado | El sistema deberá calcular el saldo a liquidar al conductor y gestionar el ciclo de vida de la liquidación (generar, transferir y anular). | `POST/GET /api/v1/liquidaciones`<br>`GET /api/v1/liquidaciones/{liquidacion_id}`<br>`GET /api/v1/liquidaciones/saldos/{beneficiario_id}`<br>`POST /api/v1/liquidaciones/{liquidacion_id}/transferencia`<br>`POST /api/v1/liquidaciones/{liquidacion_id}/anulacion` |

---

### Integración con otros módulos

- **M1 (Identidad / Keycloak):** Emite y valida tokens JWT (OIDC/OAuth2) con roles y scopes (`tarifas:*`, `pagos:*`, `liquidaciones:*`).
- **M2 (Clientes):** Provee el `cliente_id` para medios de pago y cobros.
- **M4 (Ubicación):** Provee datos de distancia/tiempo y contexto geográfico para el cálculo de tarifas.
- **M6 (Viajes):** Provee `viaje_id`, `conductor_id`, distancia y tiempos de viajes completados o cancelados (vía HTTP y eventos asíncronos en RabbitMQ).
- **M8 (Comprobantes / Notificaciones):** Consume los eventos emitidos por M7 (`pago.capturado`, `cargo_cancelacion.registrado`, `pago.reintegrado`) para generar comprobantes PDF y notificar al cliente.
- **M9 (Reservas):** Consume estimaciones de tarifas preliminares y vincula cobros a reservas.
