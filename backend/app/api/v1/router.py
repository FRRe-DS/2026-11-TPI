from fastapi import APIRouter

from app.api.v1.endpoints import (
    liquidaciones,
    liquidaciones_v1,
    medios_pago_v1,
    mercadopago_webhook,
    pagos,
    pagos_v1,
    tarifas,
    tarifas_v1,
)

api_router = APIRouter()

api_router.include_router(tarifas.router)
api_router.include_router(tarifas_v1.router)
api_router.include_router(pagos.router)
api_router.include_router(mercadopago_webhook.router)
api_router.include_router(pagos_v1.router)
api_router.include_router(medios_pago_v1.router)
api_router.include_router(liquidaciones.router)
api_router.include_router(liquidaciones_v1.router)
