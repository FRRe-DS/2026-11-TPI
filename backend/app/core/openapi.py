"""
Generación y enriquecimiento formal de la especificación OpenAPI para M7 (RNF-03).

Incorpora las convenciones acordadas en el consorcio DS 2026:
- Errores estándar según RFC 9457 (`application/problem+json` con esquema `Problema`).
- Correlación mediante encabezado `X-Request-Id` en solicitudes y respuestas.
- Seguridad con tokens JWT emitidos por M1 (Keycloak, realm `ds-2026-realm`) y scopes por dominio.
- Compatibilidad total con validación automática mediante `@apidevtools/swagger-cli`.
"""
from typing import Any, Dict, List

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from app.core.config import settings
from app.core.errors import Problema

OPENAPI_DESCRIPTION = """\
Microservicio de **Tarifas, Pagos y Liquidaciones (Módulo 7 — Grupo 11, TPI 2026)**.

Gestiona la estimación de tarifas, el registro de medios de pago, la autorización y captura
de pagos, cargos de cancelación, reintegros totales o parciales, el historial financiero
auditable y la liquidación de haberes a conductores.

### Convenciones del contrato (RNF-03)
- **Autenticación y autorización (M1 / Keycloak):** `Authorization: Bearer <JWT>` emitido por
  el realm `ds-2026-realm`. Los scopes por dominio son `tarifas:read`, `tarifas:write`,
  `pagos:read`, `pagos:write`, `liquidaciones:read` y `liquidaciones:write`. `GET /health`
  es público.
- **Correlación:** Toda solicitud puede incluir `X-Request-Id` (`^[A-Za-z0-9._-]{1,128}$`).
  Toda respuesta (exitosa o de error) devuelve `X-Request-Id`; si falta o no cumple formato,
  M7 genera un UUIDv4.
- **Errores estándar (RFC 9457):** Todas las respuestas de error utilizan
  `application/problem+json` con el esquema `Problema` (`type`, `title`, `status`, `detail`,
  `instance`). Los errores genéricos usan `type: about:blank`; los de dominio (`409`, `422`)
  usan URIs propias (`/errores/conflicto`, `/errores/no-procesable`).
- **Idempotencia (RF-7.6):** Las operaciones de pago y liquidación requieren `idempotency_key`
  para evitar cobros, reintegros o liquidaciones duplicadas ante reintentos.
- **Moneda:** Importes expresados en pesos argentinos (`ARS`) con hasta dos decimales.
"""

TAGS_METADATA: List[Dict[str, str]] = [
    {
        "name": "Health",
        "description": "Verificación de disponibilidad del servicio y conectividad con MySQL.",
    },
    {
        "name": "Tarifas",
        "description": "Consulta de parámetros tarifarios y cálculo de estimaciones de viaje (RF-7.1).",
    },
    {
        "name": "Pagos",
        "description": (
            "Gestión de medios de pago, autorizaciones, capturas, cargos por cancelación, "
            "reintegros e historial financiero con idempotencia (RF-7.2 a RF-7.7)."
        ),
    },
    {
        "name": "Medios de pago",
        "description": "Medios de pago tokenizados o en efectivo que registra cada cliente (RF-7.2, v1.1.0).",
    },
    {
        "name": "Liquidaciones",
        "description": "Generación y consulta de liquidaciones de haberes para conductores (RF-7.8).",
    },
]

# Permisos (scopes) por operación según README y contrato oficial M1/M7
SCOPES_POR_OPERACION: Dict[str, List[str]] = {
    # Rutas legacy
    "obtenerParametrosTarifa": ["tarifas:read"],
    "estimarTarifa": ["tarifas:read"],
    "registrarMedioPago": ["pagos:write"],
    "listarMediosPago": ["pagos:read"],
    "autorizarPago": ["pagos:write"],
    "capturarPago": ["pagos:write"],
    "cancelarPago": ["pagos:write"],
    "reintegrarPago": ["pagos:write"],
    "obtenerPagoPorViaje": ["pagos:read"],
    "obtenerHistorialFinanciero": ["pagos:read"],
    "crearLiquidacion": ["liquidaciones:write"],
    "listarLiquidacionesConductor": ["liquidaciones:read"],
    # Rutas contrato oficial /api/v1/
    "estimarTarifaV1": ["tarifas:read"],
    "calcularTarifaFinal": ["tarifas:write"],
    "obtenerTarifaFinal": ["tarifas:read"],
    "listarReglas": ["tarifas:read"],
    "crearRegla": ["tarifas:write"],
    "obtenerRegla": ["tarifas:read"],
    "actualizarRegla": ["tarifas:write"],
    "crearPago": ["pagos:write"],
    "listarPagos": ["pagos:read"],
    "obtenerPago": ["pagos:read"],
    "listarMovimientos": ["pagos:read"],
    "registrarCargoCancelacion": ["pagos:write"],
    "reembolsarPago": ["pagos:write"],
    "listarReembolsos": ["pagos:read"],
    "registrarMedioPagoV1": ["pagos:write"],
    "listarMediosPagoV1": ["pagos:read"],
    "actualizarMedioPago": ["pagos:write"],
    "eliminarMedioPago": ["pagos:write"],
    "generarLiquidacion": ["liquidaciones:write"],
    "listarLiquidaciones": ["liquidaciones:read"],
    "obtenerSaldo": ["liquidaciones:read"],
    "obtenerLiquidacion": ["liquidaciones:read"],
    "confirmarTransferencia": ["liquidaciones:write"],
    "anularLiquidacion": ["liquidaciones:write"],
}

# Operaciones públicas sin Bearer JWT (salud y webhook con X-Webhook-Secret)
OPERACIONES_SIN_JWT = {"verificarSalud", "webhookPasarela"}

# Operaciones POST con Idempotency-Key que devuelven 201 al crear y 200 en reintento idempotente
OPERACIONES_CREACION_IDEMPOTENTE = {
    "crearPago",
    "registrarCargoCancelacion",
    "reembolsarPago",
}

# Respuestas de error de dominio/operación adicionales que pueden ocurrir por endpoint
ERRORES_POR_OPERACION: Dict[str, List[str]] = {
    "verificarSalud": ["500", "503"],
    # Rutas legacy
    "obtenerParametrosTarifa": ["401", "403", "500", "503"],
    "estimarTarifa": ["400", "401", "403", "404", "422", "500", "503"],
    "registrarMedioPago": ["400", "401", "403", "422", "500", "503"],
    "listarMediosPago": ["401", "403", "500", "503"],
    "autorizarPago": ["401", "403", "404", "409", "422", "500", "503"],
    "capturarPago": ["401", "403", "404", "409", "422", "500", "503"],
    "cancelarPago": ["401", "403", "404", "409", "422", "500", "503"],
    "reintegrarPago": ["400", "401", "403", "404", "409", "422", "500", "503"],
    "obtenerPagoPorViaje": ["401", "403", "404", "500", "503"],
    "obtenerHistorialFinanciero": ["401", "403", "404", "500", "503"],
    "crearLiquidacion": ["400", "401", "403", "409", "422", "500", "503"],
    "listarLiquidacionesConductor": ["401", "403", "500", "503"],
    # Rutas contrato oficial /api/v1/
    "estimarTarifaV1": ["400", "401", "403", "413", "415", "422", "500", "503"],
    "calcularTarifaFinal": ["400", "401", "403", "409", "413", "415", "422", "500", "503"],
    "obtenerTarifaFinal": ["400", "401", "403", "404", "500", "503"],
    "listarReglas": ["400", "401", "403", "500", "503"],
    "crearRegla": ["400", "401", "403", "413", "415", "422", "500", "503"],
    "obtenerRegla": ["400", "401", "403", "404", "500", "503"],
    "actualizarRegla": ["400", "401", "403", "404", "413", "415", "422", "500", "503"],
    "crearPago": ["400", "401", "403", "404", "409", "413", "415", "422", "500", "503"],
    "listarPagos": ["400", "401", "403", "500", "503"],
    "obtenerPago": ["400", "401", "403", "404", "500", "503"],
    "listarMovimientos": ["400", "401", "403", "404", "500", "503"],
    "webhookPasarela": ["400", "401", "404", "409", "413", "415", "422", "500", "503"],
    "registrarCargoCancelacion": ["400", "401", "403", "409", "413", "415", "422", "500", "503"],
    "reembolsarPago": ["400", "401", "403", "404", "409", "413", "415", "422", "500", "503"],
    "listarReembolsos": ["400", "401", "403", "404", "500", "503"],
    "registrarMedioPagoV1": ["400", "401", "403", "409", "413", "415", "422", "500", "503"],
    "listarMediosPagoV1": ["400", "401", "403", "500", "503"],
    "actualizarMedioPago": ["400", "401", "403", "404", "413", "415", "422", "500", "503"],
    "eliminarMedioPago": ["400", "401", "403", "404", "500", "503"],
    "generarLiquidacion": ["400", "401", "403", "409", "413", "415", "422", "500", "503"],
    "listarLiquidaciones": ["400", "401", "403", "500", "503"],
    "obtenerSaldo": ["400", "401", "403", "500", "503"],
    "obtenerLiquidacion": ["400", "401", "403", "404", "500", "503"],
    "confirmarTransferencia": ["400", "401", "403", "404", "409", "413", "415", "422", "500", "503"],
    "anularLiquidacion": ["400", "401", "403", "404", "409", "500", "503"],
}

REF_RESPUESTA_POR_STATUS: Dict[str, str] = {
    "400": "#/components/responses/SolicitudInvalida",
    "401": "#/components/responses/NoAutenticado",
    "403": "#/components/responses/SinPermiso",
    "404": "#/components/responses/NoEncontrado",
    "409": "#/components/responses/Conflicto",
    "413": "#/components/responses/CuerpoDemasiadoGrande",
    "415": "#/components/responses/TipoNoSoportado",
    "422": "#/components/responses/NoProcesable",
    "500": "#/components/responses/ErrorInterno",
    "503": "#/components/responses/ServicioNoDisponible",
}


def _convertir_a_openapi_30(nodo: Any) -> Any:
    """
    Normaliza constructos de JSON Schema 2020-12 (OpenAPI 3.1) a OpenAPI 3.0.3
    para garantizar compatibilidad estricta con `@apidevtools/swagger-cli`.
    """
    if isinstance(nodo, list):
        return [_convertir_a_openapi_30(item) for item in nodo]
    if not isinstance(nodo, dict):
        return nodo

    resultado: Dict[str, Any] = {}
    for clave, valor in nodo.items():
        if clave == "examples" and isinstance(valor, list) and valor:
            resultado["example"] = valor[0]
            continue
        if clave == "const":
            resultado["enum"] = [valor]
            continue
        if (
            clave == "exclusiveMinimum"
            and isinstance(valor, (int, float))
            and not isinstance(valor, bool)
        ):
            resultado["minimum"] = valor
            resultado["exclusiveMinimum"] = True
            continue
        if (
            clave == "exclusiveMaximum"
            and isinstance(valor, (int, float))
            and not isinstance(valor, bool)
        ):
            resultado["maximum"] = valor
            resultado["exclusiveMaximum"] = True
            continue
        resultado[clave] = _convertir_a_openapi_30(valor)

    # Convertir `anyOf: [<schema>, {type: "null"}]` en `<schema>` + `nullable: true`
    any_of = resultado.get("anyOf")
    if isinstance(any_of, list):
        no_nulos = [item for item in any_of if item != {"type": "null"}]
        tiene_nulo = len(no_nulos) != len(any_of)
        if tiene_nulo:
            resultado.pop("anyOf")
            if len(no_nulos) == 1:
                unico = no_nulos[0]
                if "$ref" in unico:
                    resultado["allOf"] = [unico]
                else:
                    resultado.update(unico)
                resultado["nullable"] = True
            elif len(no_nulos) > 1:
                resultado["oneOf"] = no_nulos
                resultado["nullable"] = True

    return resultado


def construir_esquema_openapi(app: FastAPI) -> Dict[str, Any]:
    """Construye la especificación OpenAPI 3.0.3 enriquecida para M7."""
    esquema = get_openapi(
        title=settings.PROJECT_NAME,
        version=settings.VERSION,
        description=OPENAPI_DESCRIPTION,
        routes=app.routes,
        tags=TAGS_METADATA,
    )

    # Normalizar a OpenAPI 3.0.3 para máxima interoperabilidad y validación con swagger-cli
    esquema = _convertir_a_openapi_30(esquema)
    esquema["openapi"] = "3.0.3"
    esquema["servers"] = [
        {
            "url": "/",
            "description": "Relativa al host donde se despliegue el servicio (local: http://localhost:8000)",
        },
        {
            "url": "http://localhost:8000",
            "description": "Entorno de desarrollo local",
        },
    ]

    components = esquema.setdefault("components", {})
    schemas = components.setdefault("schemas", {})

    # Reemplazar los schemas legacy de FastAPI por el esquema RFC 9457 del consorcio
    schemas.pop("HTTPValidationError", None)
    schemas.pop("ValidationError", None)
    schemas["Problema"] = _convertir_a_openapi_30(Problema.model_json_schema())
    schemas["Problema"]["description"] = (
        "Esquema estándar de error según RFC 9457 (Problem Details) acordado por el consorcio."
    )

    # Esquemas de seguridad (Keycloak M1)
    scopes = {
        "tarifas:read": "Consultar parámetros tarifarios y calcular estimaciones de tarifa.",
        "tarifas:write": "Administrar reglas y parámetros tarifarios.",
        "pagos:read": "Consultar medios de pago, estado de pagos e historial financiero.",
        "pagos:write": "Registrar medios de pago, autorizar, capturar, cancelar con cargo y reintegrar.",
        "liquidaciones:read": "Consultar liquidaciones de haberes de conductores.",
        "liquidaciones:write": "Generar liquidaciones de haberes para conductores.",
    }
    components["securitySchemes"] = {
        "oauth2": {
            "type": "oauth2",
            "description": (
                "Tokens JWT emitidos por M1 (Keycloak, realm `ds-2026-realm`). "
                "Los microservicios utilizan `clientCredentials`; los usuarios utilizan `authorizationCode`."
            ),
            "flows": {
                "clientCredentials": {
                    "tokenUrl": "http://localhost:8080/realms/ds-2026-realm/protocol/openid-connect/token",
                    "scopes": dict(scopes),
                },
                "authorizationCode": {
                    "authorizationUrl": "http://localhost:8080/realms/ds-2026-realm/protocol/openid-connect/auth",
                    "tokenUrl": "http://localhost:8080/realms/ds-2026-realm/protocol/openid-connect/token",
                    "scopes": dict(scopes),
                },
            },
        },
        "bearerAuth": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
            "description": "Token JWT Bearer emitido por Keycloak (`Authorization: Bearer <token>`).",
        },
    }

    # Parámetros y encabezados reutilizables
    components["parameters"] = {
        "XRequestId": {
            "name": "X-Request-Id",
            "in": "header",
            "required": False,
            "description": (
                "Identificador único de solicitud (1 a 128 caracteres: letras, números, `.`, `_`, `-`). "
                "Si se omite o es inválido, M7 genera un UUIDv4 y lo devuelve en la respuesta."
            ),
            "schema": {
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9._-]{1,128}$",
            },
        },
        "XCorrelationId": {
            "name": "X-Correlation-ID",
            "in": "header",
            "required": False,
            "description": (
                "Identificador de correlación distribuida propagado en logs JSON, trazas OpenTelemetry "
                "y llamadas salientes (RNF-14). Si se omite, adopta el valor de `X-Request-Id`."
            ),
            "schema": {
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9._-]{1,128}$",
            },
        },
    }

    components["headers"] = {
        "XRequestId": {
            "description": "Identificador único de solicitud devuelto en toda respuesta de M7.",
            "schema": {
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9._-]{1,128}$",
            },
        },
        "XCorrelationId": {
            "description": "Identificador de correlación distribuida devuelto en toda respuesta de M7 (RNF-14).",
            "schema": {
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9._-]{1,128}$",
            },
        },
        "Location": {
            "description": "URL del recurso creado.",
            "schema": {
                "type": "string",
                "format": "uri-reference",
            },
        },
        "RetryAfter": {
            "description": "Segundos sugeridos antes de reintentar la solicitud.",
            "schema": {
                "type": "integer",
                "minimum": 1,
            },
        },
    }

    def _resp_problema(descripcion: str, incluir_retry_after: bool = False) -> Dict[str, Any]:
        headers: Dict[str, Any] = {
            "X-Request-Id": {"$ref": "#/components/headers/XRequestId"},
            "X-Correlation-ID": {"$ref": "#/components/headers/XCorrelationId"},
        }
        if incluir_retry_after:
            headers["Retry-After"] = {"$ref": "#/components/headers/RetryAfter"}
        return {
            "description": descripcion,
            "headers": headers,
            "content": {
                "application/problem+json": {
                    "schema": {"$ref": "#/components/schemas/Problema"}
                }
            },
        }

    components["responses"] = {
        "SolicitudInvalida": _resp_problema(
            "Solicitud inválida: datos de negocio o formato incorrectos (RFC 9457)."
        ),
        "NoAutenticado": _resp_problema(
            "No autenticado: falta el token JWT (o secreto de webhook) o no es válido (RFC 9457)."
        ),
        "SinPermiso": _resp_problema(
            "Sin permiso: el token no posee el scope o rol requerido (RFC 9457)."
        ),
        "NoEncontrado": _resp_problema(
            "Recurso no encontrado en M7 (RFC 9457)."
        ),
        "Conflicto": _resp_problema(
            "Conflicto de estado o regla de negocio incompatible (RFC 9457)."
        ),
        "CuerpoDemasiadoGrande": _resp_problema(
            "El cuerpo de la solicitud supera el límite de 1 MiB (RFC 9457)."
        ),
        "TipoNoSoportado": _resp_problema(
            "El encabezado Content-Type del cuerpo debe ser application/json (RFC 9457)."
        ),
        "NoProcesable": _resp_problema(
            "Entidad no procesable: regla de negocio o esquema inválido (RFC 9457)."
        ),
        "ErrorInterno": _resp_problema(
            "Error interno inesperado en M7 sin exposición de detalles sensibles (RFC 9457)."
        ),
        "ServicioNoDisponible": _resp_problema(
            "Servicio, base de datos o pasarela temporalmente no disponible (RFC 9457).",
            incluir_retry_after=True,
        ),
    }

    # Enriquecer cada operación con X-Request-Id, X-Correlation-ID, security scopes y respuestas RFC 9457
    metodos_http = {"get", "post", "put", "patch", "delete", "options", "head"}
    for path_item in esquema.get("paths", {}).values():
        path_params = path_item.setdefault("parameters", [])
        if {"$ref": "#/components/parameters/XRequestId"} not in path_params:
            path_params.append({"$ref": "#/components/parameters/XRequestId"})
        if {"$ref": "#/components/parameters/XCorrelationId"} not in path_params:
            path_params.append({"$ref": "#/components/parameters/XCorrelationId"})

        for metodo, operacion in path_item.items():
            if metodo not in metodos_http or not isinstance(operacion, dict):
                continue

            op_id = operacion.get("operationId", "")

            # Seguridad declarada por operación
            if op_id in OPERACIONES_SIN_JWT:
                operacion["security"] = []
            elif op_id in SCOPES_POR_OPERACION:
                scopes_op = SCOPES_POR_OPERACION[op_id]
                operacion["security"] = [
                    {"oauth2": scopes_op},
                    {"bearerAuth": []},
                ]

            responses = operacion.setdefault("responses", {})

            # Agregar X-Request-Id, X-Correlation-ID (y Location en 201) a respuestas 2xx
            for status_code, resp_obj in list(responses.items()):
                if status_code.startswith("2") and isinstance(resp_obj, dict) and "$ref" not in resp_obj:
                    resp_headers = resp_obj.setdefault("headers", {})
                    resp_headers.setdefault(
                        "X-Request-Id", {"$ref": "#/components/headers/XRequestId"}
                    )
                    resp_headers.setdefault(
                        "X-Correlation-ID", {"$ref": "#/components/headers/XCorrelationId"}
                    )
                    if status_code == "201":
                        resp_headers.setdefault(
                            "Location", {"$ref": "#/components/headers/Location"}
                        )

            # Documentar 200 (respuesta idempotente) en POST de creación con Idempotency-Key
            if op_id in OPERACIONES_CREACION_IDEMPOTENTE and "201" in responses and "200" not in responses:
                resp_201 = responses["201"]
                if isinstance(resp_201, dict):
                    responses["200"] = {
                        "description": (
                            "Respuesta idempotente: se devuelve el resultado original "
                            "asociado a la misma Idempotency-Key sin repetir la operación."
                        ),
                        "headers": {
                            "X-Request-Id": {"$ref": "#/components/headers/XRequestId"},
                            "X-Correlation-ID": {"$ref": "#/components/headers/XCorrelationId"},
                        },
                        "content": resp_201.get("content", {}),
                    }

            # Reemplazar 422 por defecto de FastAPI por la respuesta estándar RFC 9457
            if "422" in responses:
                responses["422"] = {"$ref": REF_RESPUESTA_POR_STATUS["422"]}

            # Garantizar las respuestas de error estándar esperadas para cada operación
            for status_err in ERRORES_POR_OPERACION.get(op_id, ["500", "503"]):
                responses[status_err] = {"$ref": REF_RESPUESTA_POR_STATUS[status_err]}

    return esquema


def configurar_openapi(app: FastAPI) -> None:
    """Asocia el generador personalizado de OpenAPI a la aplicación FastAPI."""

    def custom_openapi() -> Dict[str, Any]:
        if app.openapi_schema:
            return app.openapi_schema
        app.openapi_schema = construir_esquema_openapi(app)
        return app.openapi_schema

    app.openapi = custom_openapi  # type: ignore[method-assign]
