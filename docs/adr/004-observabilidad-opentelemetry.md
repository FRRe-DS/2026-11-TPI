# ADR-004: Observabilidad con OpenTelemetry y Stack `grafana/otel-lgtm`

* **Estado**: Aceptado
* **Fecha**: 2026-11-29

## Contexto

Para diagnosticar latencias en cálculos de tarifas, monitorear tasas de éxito o rechazo en operaciones de pago y disponer de trazas distribuidas sin acoplar el código a un proveedor propietario, se requiere instrumentación estándar de telemetría.

## Decisión

1. Instrumentar la API con la API estándar de **OpenTelemetry** en `app/core/metricas.py`, definiendo métricas de negocio específicas:
   * `m7.tarifas.estimaciones` (Counter por `tipo_vehiculo` y `resultado`).
   * `m7.tarifas.calculo.duracion` (Histogram en `ms`).
   * `m7.pagos.operaciones` (Counter por `operacion`, `resultado` y `codigo`).
2. Aplicar estas métricas de forma declarativa mediante decoradores (`@medir_estimacion`, `@medir_operacion_pago`) sobre los servicios, manteniendo la lógica de negocio limpia.
3. Incorporar en `docker-compose.yaml` el contenedor todo-en-uno `grafana/otel-lgtm` (`m7_observabilidad`), recibiendo señales vía **OTLP gRPC (`4317`)** hacia Tempo, Prometheus, Loki y Grafana (`3000`).

## Consecuencias

* **Positivas**:
  * Visibilidad inmediata de métricas de negocio y latencias en Grafana sin modificar la lógica de endpoints.
  * Portabilidad: el exportador OTLP funciona con cualquier backend compatible mediante variables de entorno (`OTEL_EXPORTER_OTLP_ENDPOINT`).
* **Negativas / Pendientes**:
  * En TP2 (RNF-14) se evolucionará el logging actual a formato JSON estructurado con propagación del `X-Correlation-ID` hacia las trazas de Tempo/Grafana.

