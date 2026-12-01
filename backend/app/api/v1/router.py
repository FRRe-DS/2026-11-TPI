from fastapi import APIRouter

from app.api.v1.endpoints import liquidaciones, pagos, tarifas, tarifas_v1

api_router = APIRouter()

api_router.include_router(tarifas.router)
api_router.include_router(tarifas_v1.router)
api_router.include_router(pagos.router)
api_router.include_router(liquidaciones.router)
