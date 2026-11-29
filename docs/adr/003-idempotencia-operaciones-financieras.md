# ADR-003: Control de Idempotencia y Concurrencia en Operaciones Financieras

* **Estado**: Aceptado
* **Fecha**: 2026-11-29

## Contexto

En sistemas distribuidos, los reintentos por fallos de red o timeouts desde M6 (Viajes) o M9 (Reservas) pueden provocar envíos duplicados de solicitudes de autorización, captura, cancelación, reintegro o liquidación (RF-7.6 y RNF-08). Además, bajo llamadas concurrentes sobre un mismo `Pago` o `idempotency_key`, una lectura simple sin bloqueo puede generar condiciones de carrera (*race conditions*).

## Decisión

1. **Clave única (`idempotency_key`)**: Exigir `idempotency_key` en las operaciones de cobro (`PagoAutorizarRequest`, `PagoCapturarRequest`, `CargoCancelacionRequest`, `ReintegroRequest`) y liquidación (`LiquidacionRequest`), respaldada por restricción `UNIQUE` en `operaciones_financieras` y `liquidaciones`.
2. **Bloqueo pesimista `FOR UPDATE` (RNF-08)**: En operaciones sobre un `Pago` existente (`capturar_pago`, `cancelar_pago`, `reintegrar_pago`), adquirir un bloqueo de fila en MySQL mediante `_query_bloquear_pago()` (`with_for_update()` en SQLAlchemy) y realizar un **doble chequeo** de `idempotency_key` tras obtener el lock.
3. **Recuperación ante `IntegrityError`**: Capturar colisiones simultáneas en el `commit()` (por ejemplo, doble autorización concurrente del mismo `viaje_id` o `idempotency_key`), ejecutar `rollback()` y retornar el resultado idempotente si corresponde o `409 Conflict` (`M7_VIAJE_YA_TIENE_PAGO` / `M7_CONFLICTO_CONCURRENCIA`).

## Consecuencias

* **Positivas**:
  * Garantiza consistencia transaccional y evita cobros o cambios de estado duplicados incluso bajo concurrencia real (validado en `tests/test_concurrencia.py`).
  * Mantiene auditoría completa en `operaciones_financieras`.
* **Negativas / Pendientes**:
  * El bloqueo pesimista serializa transacciones concurrentes sobre la misma fila de `Pago` en MySQL (impacto acotado por fila, no bloquea la tabla completa).
  * Queda pendiente para TP2 validar consistencia de payload (`422`) cuando se reenvía la misma `idempotency_key` con distinto cuerpo según el contrato OpenAPI.
