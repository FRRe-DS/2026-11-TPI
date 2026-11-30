# ADR-006: Mensajería Asíncrona con RabbitMQ y Catálogo de Eventos (RNF-10)

* **Estado**: Aceptado
* **Fecha**: 2026-11-29

## Contexto

El requerimiento transversal **RNF-10** establece:
> *Se utilizará RabbitMQ o alternativa aprobada para flujos asíncronos acordados (TP2).*

En el Módulo 7 (**Tarifas, Pagos y Liquidaciones**):
1. Tras confirmar un cobro (`POST /pagos/capturar`), aplicar una penalidad (`POST /pagos/cancelar`) o emitir un reintegro (`POST /pagos/reintegrar`), **M8 (Notificaciones, Documentos y Soporte)** debe generar el comprobante PDF (RF-8.4) y despachar avisos al cliente.
2. Si M7 llamara síncronamente vía HTTP a M8, la latencia de generación de PDFs y envíos de notificaciones degradaría el tiempo de respuesta del viaje y un fallo en M8 bloquearía operaciones financieras críticas (violando RF-8.8 y RNF-13).
3. Los eventos emitidos deben respetar el contrato común formalizado en [`docs/catalogo-eventos.md`](../catalogo-eventos.md) (RNF-03.1).

## Decisión

1. **Broker de Mensajería**: Se adopta **RabbitMQ 3 (Management Alpine)** desplegado como contenedor `m7_rabbitmq` en `docker-compose.yaml` (puertos `5672` AMQP y `15672` UI Web), administrado en Python mediante la librería oficial **`pika`** (v1.3+).
2. **Topología de Exchanges y Enrutamiento**:
   * **Exchange Principal**: `transporte.eventos` (Tipo: `topic`, durable).
   * **Routing Keys de M7**: Nombres canónicos prefijados por módulo:
     * `m7.pago.autorizado`
     * `m7.pago.capturado`
     * `m7.pago.fallido`
     * `m7.cargo_cancelacion.registrado`
     * `m7.pago.reintegrado`
     * `m7.liquidacion.generada`
3. **Formato Estándar de Mensajes (Envelope)**:
   * Todo mensaje publicado contiene los metadatos de envoltura definidos en el catálogo común: `event_id` (UUIDv4), `event_type`, `event_version` (`"1.0"`), `occurred_at` (ISO 8601 UTC), `source` (`"m7-tarifas-pagos-liquidaciones"`), `correlation_id` (`X-Request-Id`), `idempotency_key` y el diccionario de negocio `data`.
4. **Resiliencia y Degradación Elegante (*Graceful Fallback*)**:
   * La publicación de eventos ocurre **después** del `db.commit()` en MySQL (la base de datos relacional es la fuente de verdad inmutable).
   * En `app/core/rabbitmq.py`, el publicador captura excepciones `AMQPError`. Si el broker está caído o deshabilitado (`RABBITMQ_ENABLED=false`), registra un `logger.error` y retorna sin interrumpir la respuesta HTTP exitosa hacia los clientes del consorcio.
5. **Observabilidad y Health Check**:
   * El endpoint `GET /health` verifica la conectividad con RabbitMQ (`verificar_rabbitmq_salud()`) y alerta en caso de indisponibilidad sin invalidar el probe de liveness.

## Consecuencias

* **Positivas**:
  * Desacoplamiento total entre las operaciones financieras de M7 y los procesos lentos de M8 (generación de comprobantes PDF y mensajería).
  * Cumplimiento estricto de **RNF-10** (TP2) y **RNF-03.1** (Catálogo de eventos).
  * Trazabilidad distribuida de punta a punta propagando el encabezado `X-Request-Id` dentro de `correlation_id`.
  * Alta disponibilidad: la API continúa cobrando y liquidando incluso si RabbitMQ se reinicia o sufre intermitencias.
* **Negativas / Consideraciones**:
  * Incorpora un contenedor adicional (`m7_rabbitmq`) en la infraestructura Docker.
  * Si el broker no está disponible durante la emisión, el evento no llega a la cola salvo que se implemente un patrón Outbox transaccional persistido en MySQL (previsto para evolución posterior).
