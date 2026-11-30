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
from app.db.session import get_db
from app.schemas.health import HealthResponse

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

logging.getLogger().setLevel(logging.INFO)
logger = logging.getLogger("m7")


@app.middleware("http")
async def log_requests(request: Request, call_next):
    request_id = normalizar_o_generar_request_id(request.headers.get("X-Request-Id"))
    request.state.request_id = request_id
    inicio = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        logger.exception(
            "[%s] %s %s -> 500", request_id, request.method, request.url.path
        )
        raise
    response.headers["X-Request-Id"] = request_id
    duracion_ms = (time.perf_counter() - inicio) * 1000
    logger.info(
        "[%s] %s %s -> %s (%.1f ms)",
        request_id,
        request.method,
        request.url.path,
        response.status_code,
        duracion_ms,
    )
    return response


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
