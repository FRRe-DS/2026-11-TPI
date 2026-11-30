import logging
import time

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.v1.router import api_router
from app.core.config import settings
from app.core.errors import (
    configurar_manejadores_errores,
    normalizar_o_generar_request_id,
)
from app.core.openapi import TAGS_METADATA, configurar_openapi
from app.core.rabbitmq import verificar_rabbitmq_salud
from app.core.redis import verificar_redis_salud
from app.core.trazabilidad import (
    configurar_logging_json,
    establecer_contexto_correlacion,
    limpiar_contexto_correlacion,
    normalizar_o_generar_correlation_id,
)
from app.db.session import get_db
from app.schemas.health import HealthResponse

configurar_logging_json(logging.INFO)
logger = logging.getLogger("m7")

app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description="Microservicio de Tarifas, Pagos y Liquidaciones (Módulo 7 - TPI 2026)",
    openapi_tags=TAGS_METADATA,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

configurar_manejadores_errores(app)
app.include_router(api_router)
configurar_openapi(app)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    request_id = normalizar_o_generar_request_id(request.headers.get("X-Request-Id"))
    correlation_id = normalizar_o_generar_correlation_id(
        request.headers.get("X-Correlation-ID"),
        fallback=request_id,
    )
    viaje_id = request.headers.get("X-Viaje-Id") or request.query_params.get("viaje_id")
    reserva_id = request.headers.get("X-Reserva-Id") or request.query_params.get(
        "reserva_id"
    )

    request.state.request_id = request_id
    request.state.correlation_id = correlation_id
    tokens = establecer_contexto_correlacion(
        correlation_id=correlation_id,
        request_id=request_id,
        viaje_id=viaje_id,
        reserva_id=reserva_id,
    )

    inicio = time.perf_counter()
    try:
        try:
            response = await call_next(request)
        except Exception:
            duracion_ms = round((time.perf_counter() - inicio) * 1000, 2)
            logger.exception(
                "Error no controlado en solicitud HTTP",
                extra={
                    "http_method": request.method,
                    "http_path": request.url.path,
                    "status_code": 500,
                    "duration_ms": duracion_ms,
                },
            )
            raise

        response.headers["X-Request-Id"] = request_id
        response.headers["X-Correlation-ID"] = correlation_id
        duracion_ms = round((time.perf_counter() - inicio) * 1000, 2)
        logger.info(
            "%s %s -> %s (%.2f ms)",
            request.method,
            request.url.path,
            response.status_code,
            duracion_ms,
            extra={
                "http_method": request.method,
                "http_path": request.url.path,
                "status_code": response.status_code,
                "duration_ms": duracion_ms,
            },
        )
        return response
    finally:
        limpiar_contexto_correlacion(tokens)


@app.get(
    "/health",
    tags=["Health"],
    response_model=HealthResponse,
    operation_id="verificarSalud",
    summary="Verificar estado de salud del servicio",
)
def health_check(db: Session = Depends(get_db)):
    """Comprueba que la API responde y que existe conectividad con la base de datos MySQL."""
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(503, "La base de datos no está disponible") from exc

    if settings.REDIS_ENABLED and not verificar_redis_salud():
        logger.warning(
            "Redis no está disponible temporalmente. El microservicio opera con degradación a MySQL."
        )

    if settings.RABBITMQ_ENABLED and not verificar_rabbitmq_salud():
        logger.warning(
            "RabbitMQ no está disponible temporalmente. Los eventos asíncronos degradarán con logging de alerta."
        )

    return {"status": "ok", "service": settings.PROJECT_NAME}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)
