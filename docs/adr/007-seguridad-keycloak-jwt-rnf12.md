# ADR-007: Autenticación, Autorización y Validación de JWT con Keycloak (RNF-12)

* **Estado**: Aceptado
* **Fecha**: 2026-11-30

## Contexto

El requerimiento transversal **RNF-12** establece:
> *Autenticación y autorización basada en tokens JWT emitidos por M1 (Keycloak, realm `ds-2026-realm`). Validación de firmas, vigencia y control de acceso basado en roles o scopes OAuth2 (TP2).*

En el Módulo 7 (**Tarifas, Pagos y Liquidaciones**):
1. Los endpoints gestionan información financiera y operativa sensible: cálculo de tarifas, registro de medios de pago, autorizaciones de cargos, cobros, cancelaciones, reintegros y liquidaciones de haberes a conductores.
2. Cada operación debe estar protegida según el contrato formalizado en [`docs/openapi.yml`](../openapi.yml):
   - Estimación y consulta de tarifas: `tarifas:read`
   - Consulta de medios de pago e historial: `pagos:read`
   - Registro de medios, autorizaciones, capturas y reintegros: `pagos:write`
   - Consulta de liquidaciones: `liquidaciones:read`
   - Generación de liquidaciones: `liquidaciones:write`
   - Verificación de estado del servicio (`GET /health`): público (`security: []`).
3. Ante solicitudes no autenticadas o con permisos insuficientes, M7 debe responder estrictamente con el formato estandarizado RFC 9457 (`application/problem+json`):
   - **401 Unauthorized** (`NoAutenticado`): token faltante, malformado o expirado.
   - **403 Forbidden** (`SinPermiso`): token válido pero sin el scope requerido.
4. Para desarrollo local y pipelines de CI donde Keycloak no esté activo, debe existir un mecanismo configurable (`AUTH_DISABLED`) y capacidad de inyectar resolvers de claves para pruebas unitarias sin dependencias externas de red.

## Decisión

1. **Proveedor de Identidad y Estándar**:
   - Se utiliza **Keycloak 24** como IdP bajo el realm `ds-2026-realm`.
   - Se valida la firma de tokens mediante **RS256** utilizando las claves públicas expuestas en el endpoint JWKS (`/protocol/openid-connect/certs`).
   - Se incorpora la librería estándar **`PyJWT[crypto]`** (v2.8+) para decodificación y verificación criptográfica.
2. **Modelo de Autorización Híbrido (Scopes y Roles)**:
   - Se implementa el helper `extraer_alcances(payload)` en `app/core/security.py`, priorizando el claim estándar de OAuth2 `scope` (espacios separados), y soportando como fallback los roles en `realm_access.roles` y `resource_access.*.roles`.
3. **Fábrica de Dependencias en FastAPI**:
   - `requerir_alcance(scope_requerido: str)` se inyecta como dependencia en cada ruta de FastAPI.
   - Si no hay credenciales y `AUTH_DISABLED=true`, se provee un usuario simulado de desarrollo (`anonymous-dev`).
   - Si `AUTH_DISABLED=false` o se envían credenciales inválidas, se lanzan excepciones HTTP 401 o 403 formateadas según RFC 9457 mediante `starlette_http_exception_handler`.
4. **Caché de Claves JWKS y Resiliencia**:
   - Se utiliza `jwt.PyJWKClient` con caché en memoria (`lifespan=3600`) para evitar llamados redundantes a Keycloak en cada petición HTTP.
   - Se provee `set_custom_key_resolver` para permitir a las pruebas unitarias y de integración forjar claves RSA en memoria sin depender de un contenedor Keycloak activo.

## Consecuencias

* **Positivas**:
  * Cumplimiento estricto del requerimiento **RNF-12** y alineación con los contratos de seguridad del consorcio en `docs/openapi.yml`.
  * Protección granular de endpoints financieros según el principio de mínimo privilegio.
  * Respuestas homogéneas de error en formato RFC 9457 con cabeceras de correlación `X-Request-Id` y `X-Correlation-ID`.
  * Cobertura de tests al 100% en CI sin latencia ni dependencia de infraestructura externa.
* **Negativas / Consideraciones**:
  * Requiere sincronizar los clientes y scopes en Keycloak para entornos reales de producción/staging.
