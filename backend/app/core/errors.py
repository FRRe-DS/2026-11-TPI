"""
Manejo centralizado de errores según RFC 9457 (Problem Details) y convenciones
del consorcio DS 2026 (M7).

Convenciones:
- Media type de errores: `application/problem+json` con esquema `Problema`.
- Encabezado de correlación en toda respuesta (exitosa o de error): `X-Request-Id`.
- Errores genéricos (400, 401, 403, 404, 405, 413, 415, 500, 503): `type: about:blank`.
- Errores de dominio / validación (409, 422): `type` propio (`/errores/...`).
"""
import re
import uuid
from typing import Any, Dict, List, Optional, Union

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.resiliencia import DependenciaNoDisponibleError
from app.core.trazabilidad import (
    CLAVES_SENSIBLES,
    MARCADOR_REDACCION,
    normalizar_o_generar_correlation_id,
    sanitizar_datos,
)

MEDIA_TYPE_PROBLEM = "application/problem+json"
X_REQUEST_ID_REGEX = re.compile(r"^[A-Za-z0-9._-]{1,128}$")

TITULOS_HTTP: Dict[int, str] = {
    400: "Solicitud inválida",
    401: "No autenticado",
    403: "Sin permiso",
    404: "No encontrado",
    405: "Método no permitido",
    409: "Conflicto",
    413: "Cuerpo demasiado grande",
    415: "Tipo de contenido no soportado",
    422: "Entidad no procesable",
    500: "Error interno",
    503: "Servicio no disponible",
}

TIPOS_DOMINIO: Dict[int, str] = {
    409: "/errores/conflicto",
    422: "/errores/no-procesable",
}


class Problema(BaseModel):
    """Esquema estándar de error según RFC 9457 (Problem Details)."""

    type: str = Field(
        default="about:blank",
        description="Referencia URI que identifica el tipo de error (`about:blank` para genéricos o `/errores/...` para dominio).",
        examples=["about:blank", "/errores/conflicto"],
    )
    title: str = Field(
        ...,
        description="Resumen corto y legible del error en español.",
        examples=["No encontrado", "Solicitud inválida", "Conflicto"],
    )
    status: int = Field(
        ...,
        ge=400,
        le=599,
        description="Código de estado HTTP del error.",
        examples=[400, 404, 409, 422, 503],
    )
    detail: Optional[Union[str, Dict[str, Any], List[Any]]] = Field(
        default=None,
        description="Detalle explicativo o código específico del error (ej. `M7_PAGO_NO_ENCONTRADO` o detalle de validaciones).",
        examples=["M7_PAGO_NO_ENCONTRADO"],
    )
    instance: Optional[str] = Field(
        default=None,
        description="Ruta del recurso donde ocurrió el error.",
        examples=["/pagos/viaje-123"],
    )


def normalizar_o_generar_request_id(valor: Optional[str]) -> str:
    """Devuelve el `X-Request-Id` si cumple el formato acordado; si no, genera un UUIDv4."""
    if valor and X_REQUEST_ID_REGEX.match(valor.strip()):
        return valor.strip()
    return str(uuid.uuid4())


def obtener_request_id(request: Request) -> str:
    """Recupera o inicializa el `request_id` asociado a la solicitud actual."""
    req_id = getattr(request.state, "request_id", None)
    if req_id:
        return req_id
    req_id = normalizar_o_generar_request_id(request.headers.get("X-Request-Id"))
    request.state.request_id = req_id
    return req_id


def obtener_correlation_id(request: Request, fallback: str) -> str:
    """Recupera o inicializa el `correlation_id` asociado a la solicitud actual."""
    corr_id = getattr(request.state, "correlation_id", None)
    if corr_id:
        return corr_id
    corr_id = normalizar_o_generar_correlation_id(
        request.headers.get("X-Correlation-ID"),
        fallback=fallback,
    )
    request.state.correlation_id = corr_id
    return corr_id


def crear_respuesta_problema(
    request: Request,
    status: int,
    title: str,
    detail: Optional[Union[str, Dict[str, Any], List[Any]]] = None,
    tipo: Optional[str] = None,
    headers: Optional[Dict[str, str]] = None,
) -> JSONResponse:
    """Construye una respuesta `application/problem+json` con `X-Request-Id` y `X-Correlation-ID`."""
    request_id = obtener_request_id(request)
    correlation_id = obtener_correlation_id(request, fallback=request_id)
    resp_headers: Dict[str, str] = {
        "X-Request-Id": request_id,
        "X-Correlation-ID": correlation_id,
    }
    if headers:
        resp_headers.update(headers)

    if status == 503 and "Retry-After" not in resp_headers:
        resp_headers["Retry-After"] = "5"

    problema_type = tipo if tipo is not None else TIPOS_DOMINIO.get(status, "about:blank")
    contenido: Dict[str, Any] = {
        "type": problema_type,
        "title": title,
        "status": status,
        "instance": request.url.path,
    }
    if detail is not None:
        encoded_detail = jsonable_encoder(
            detail, custom_encoder={Exception: str}
        )
        contenido["detail"] = sanitizar_datos(encoded_detail)

    return JSONResponse(
        status_code=status,
        content=contenido,
        headers=resp_headers,
        media_type=MEDIA_TYPE_PROBLEM,
    )


async def starlette_http_exception_handler(
    request: Request, exc: StarletteHTTPException
) -> JSONResponse:
    """Convierte `HTTPException` a formato estándar RFC 9457 preservando `detail`."""
    status = exc.status_code
    title = TITULOS_HTTP.get(status, "Error de solicitud")
    raw_headers = getattr(exc, "headers", None)
    headers = dict(raw_headers) if raw_headers else {}
    return crear_respuesta_problema(
        request=request,
        status=status,
        title=title,
        detail=exc.detail,
        headers=headers,
    )


def _sanitizar_errores_validacion(errores: List[Any]) -> List[Any]:
    """Sanitiza errores de Pydantic evitando exponer valores de campos sensibles en `input`."""
    sanitizados: List[Any] = []
    for err in errores:
        if not isinstance(err, dict):
            sanitizados.append(sanitizar_datos(err))
            continue
        copia = dict(err)
        loc = copia.get("loc") or ()
        clave_campo = str(loc[-1]).strip().lower() if loc else ""
        if "input" in copia:
            if clave_campo in CLAVES_SENSIBLES:
                copia["input"] = MARCADOR_REDACCION
            else:
                copia["input"] = sanitizar_datos(copia["input"])
        sanitizados.append(sanitizar_datos(copia))
    return sanitizados


async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """Convierte errores de validación de Pydantic/FastAPI a RFC 9457 (422)."""
    return crear_respuesta_problema(
        request=request,
        status=422,
        title=TITULOS_HTTP[422],
        detail=_sanitizar_errores_validacion(list(exc.errors())),
        tipo="/errores/no-procesable",
    )


async def sqlalchemy_exception_handler(
    request: Request, exc: SQLAlchemyError
) -> JSONResponse:
    """Devuelve 503 en formato RFC 9457 ante indisponibilidad de la base de datos."""
    return crear_respuesta_problema(
        request=request,
        status=503,
        title=TITULOS_HTTP[503],
        detail="La base de datos no está disponible",
        tipo="about:blank",
        headers={"Retry-After": "5"},
    )


async def general_exception_handler(
    request: Request, exc: Exception
) -> JSONResponse:
    """Devuelve 500 en formato RFC 9457 sin exponer detalles internos."""
    return crear_respuesta_problema(
        request=request,
        status=500,
        title=TITULOS_HTTP[500],
        detail="Error interno inesperado en M7",
        tipo="about:blank",
    )


async def dependencia_no_disponible_handler(
    request: Request, exc: DependenciaNoDisponibleError
) -> JSONResponse:
    """Devuelve 503 RFC 9457 con Retry-After cuando falla una dependencia externa (RNF-13)."""
    return crear_respuesta_problema(
        request=request,
        status=exc.status,
        title=exc.title,
        detail=exc.detail,
        tipo=exc.tipo,
        headers={"Retry-After": str(exc.retry_after)},
    )


class ProblemaDominioError(Exception):
    """Excepción de dominio RFC 9457 con `type` propio (ej. `/errores/...`)."""

    def __init__(
        self,
        status: int,
        title: str,
        detail: Optional[Union[str, Dict[str, Any], List[Any]]] = None,
        tipo: str = "/errores/no-procesable",
        headers: Optional[Dict[str, str]] = None,
    ):
        self.status = status
        self.title = title
        self.detail = detail
        self.tipo = tipo
        self.headers = headers or {}
        super().__init__(str(detail) if detail else title)


async def problema_dominio_handler(
    request: Request, exc: ProblemaDominioError
) -> JSONResponse:
    """Devuelve respuestas RFC 9457 para excepciones de dominio con `type` personalizado."""
    return crear_respuesta_problema(
        request=request,
        status=exc.status,
        title=exc.title,
        detail=exc.detail,
        tipo=exc.tipo,
        headers=exc.headers,
    )


def configurar_manejadores_errores(app: FastAPI) -> None:
    """Registra los manejadores de errores RFC 9457 en la instancia de FastAPI."""
    app.add_exception_handler(
        DependenciaNoDisponibleError, dependencia_no_disponible_handler
    )
    app.add_exception_handler(ProblemaDominioError, problema_dominio_handler)
    app.add_exception_handler(StarletteHTTPException, starlette_http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(SQLAlchemyError, sqlalchemy_exception_handler)
    app.add_exception_handler(Exception, general_exception_handler)
