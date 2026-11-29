# ADR-002: Manejo de Errores RFC 9457 y Correlación con `X-Request-Id`

* **Estado**: Aceptado
* **Fecha**: 2026-11-29

## Contexto

El contrato común acordado entre los grupos (`docs/openapi.yml`) exige que todas las respuestas de error utilicen el estándar **RFC 9457** (`application/problem+json`) con el esquema `Problema` (`type`, `title`, `status`, `detail`, `instance`), títulos estandarizados en español para errores genéricos (`type: about:blank`), `type` propios para errores de dominio y propagación del encabezado `X-Request-Id` en toda respuesta.

## Decisión

1. Centralizar el manejo de errores en `app/core/errors.py` mediante una jerarquía basada en `AppException` y manejadores globales registrados con `configurar_manejadores_errores(app)` en `app/main.py`.
2. Mapear `RequestValidationError` de FastAPI/Pydantic al código HTTP **`400 Solicitud inválida`** con `Content-Type: application/problem+json`, reservando `422` para errores de reglas de negocio (`NoProcesableError`), tal como dicta el contrato.
3. Implementar un middleware HTTP en `app/main.py` (`log_requests`) que valida el encabezado `X-Request-Id` contra la expresión regular `^[A-Za-z0-9._-]{1,128}$` o genera un UUID v4 si falta o es inválido, devolviéndolo siempre en la respuesta y registrándolo en los logs.

## Consecuencias

* **Positivas**:
  * Respuestas de error uniformes y conformes al contrato en toda la API sin duplicar lógica en cada endpoint.
  * Trazabilidad punta a punta por solicitud mediante `X-Request-Id`.
* **Negativas / Pendientes**:
  * Algunos servicios (`pagos.py`, `tarifas.py`, `medios_pago.py`) aún lanzan `HTTPException` estándar en ciertos casos; aunque el manejador global las convierte a `application/problem+json`, conviene migrarlas progresivamente a las excepciones de dominio de `core/errors.py`.

