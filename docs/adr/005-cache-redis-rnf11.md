# ADR-005: Estrategia de Caché y Estado Efímero con Redis (RNF-11)

* **Estado**: Aceptado
* **Fecha**: 2026-11-29

## Contexto

El requerimiento transversal **RNF-11** exige que:
> *Redis o alternativa aprobada administrará estado efímero, TTL e invalidación cuando corresponda (TP2).*

En el Módulo 7 (**Tarifas, Pagos y Liquidaciones**):
1. Las operaciones de cálculo de estimación (`POST /tarifas/estimar`) y consulta de tarifas (`GET /tarifas/parametros`) acceden con alta frecuencia a la tabla `parametros_tarifa`. Ante escenarios de alta concurrencia (como los evaluados en las pruebas de carga con K6), consultar repetidamente MySQL genera latencia e I/O redundante.
2. Las solicitudes financieras repetidas por reintentos o fallos de red con la misma clave de idempotencia (`idempotency_key`) deben resolverse de forma ultrarrápida sin necesidad de adquirir locks pesimistas `FOR UPDATE` en la base de datos relacional.
3. El sistema no debe fallar si la infraestructura de caché no está disponible temporalmente (*resiliencia y degradación elegante*).

## Decisión

1. **Motor de Caché**: Se adopta **Redis 7 (Alpine)** desplegado como contenedor `m7_redis` en `docker-compose.yaml` (puerto `6379`), administrado mediante la librería oficial `redis-py` (v5+).
2. **Patrón Cache-Aside para Tarifas (RF-7.1 / RNF-11)**:
   * **Clave de colección**: `m7:tarifas:parametros:todos` con TTL configurable (`REDIS_TTL_PARAMETROS`, por defecto 300 segundos / 5 min).
   * **Clave individual por vehículo**: `m7:tarifas:parametro:{tipo_vehiculo}` con TTL de 300 segundos.
   * **Lectura**: Al estimar o listar parámetros, el servicio consulta primero Redis. Si hay *cache hit*, retorna el valor inmediatamente; si hay *cache miss*, lee de MySQL, guarda en Redis con TTL y responde.
   * **Invalidación**: Función `invalidar_cache_tarifas()` que elimina las claves ante cambios o actualizaciones administrativas de tarifas.
3. **Short-circuit de Idempotencia en Memoria (RF-7.6 / RNF-09 / RNF-11)**:
   * **Clave**: `m7:idempotencia:{idempotency_key}` con TTL de 24 horas (`REDIS_TTL_IDEMPOTENCIA`, por defecto 86400 segundos).
   * Toda respuesta exitosa de autorización, captura, cancelación, reintegro o liquidación se persiste en Redis con su payload JSON serializado.
   * Si entra una solicitud repetida con la misma `idempotency_key`, el servicio la resuelve desde memoria en < 2 ms sin tocar la base de datos MySQL ni bloquear filas.
4. **Degradación Elegante (*Graceful Fallback*)**:
   * En `app/core/redis.py`, todas las llamadas a Redis están encapsuladas con captura de `RedisError`. Si Redis está caído o deshabilitado (`REDIS_ENABLED=false`), las operaciones registran una advertencia y retornan `None`, permitiendo que el servicio degrade transparentemente a MySQL sin interrumpir la operación de los clientes.
5. **Observabilidad y Health Check**:
   * El endpoint `GET /health` comprueba la salud de Redis sin bloquear la liveness probe en caso de caída temporal.

## Consecuencias

* **Positivas**:
  * Reducción drástica del tiempo de respuesta en estimaciones de tarifas masivas y reintentos idempotentes.
  * Disminución de la contención de bloqueos `FOR UPDATE` en MySQL.
  * Cumplimiento estricto del requerimiento **RNF-11** para la etapa TP2.
  * Tolerancia a fallos: la API continúa operativa aun si el contenedor de Redis se detiene.
* **Negativas / Consideraciones**:
  * Requiere un contenedor adicional (`m7_redis`) en el despliegue de desarrollo y producción.
  * Si los parámetros de tarifas se actualizan directamente por SQL fuera de la API, debe esperarse a que expire el TTL (5 min) o invocarse la invalidación explícita.
