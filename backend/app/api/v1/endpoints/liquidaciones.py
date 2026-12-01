from typing import Any, Dict, List
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.security import requerir_alcance
from app.db.session import get_db
from app.schemas.liquidaciones import (
    CrearLiquidacionResponse,
    LiquidacionRequest,
    LiquidacionResponse,
)
from app.services import liquidaciones as liquidaciones_service

router = APIRouter(prefix="/liquidaciones", tags=["Liquidaciones"])


@router.post(
    "",
    response_model=CrearLiquidacionResponse,
    operation_id="crearLiquidacion",
    summary="Crear liquidación de conductor",
    dependencies=[Depends(requerir_alcance("liquidaciones:write"))],
)
def crear_liquidacion(
    datos: LiquidacionRequest, db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """Crea una liquidación de haberes para un conductor con control de idempotencia (RF-7.8)."""
    return liquidaciones_service.crear_liquidacion(datos, db)


@router.get(
    "/{conductor_id}",
    response_model=List[LiquidacionResponse],
    operation_id="listarLiquidacionesConductor",
    summary="Listar liquidaciones de un conductor",
    dependencies=[Depends(requerir_alcance("liquidaciones:read"))],
)
def listar_liquidaciones_conductor(
    conductor_id: str, db: Session = Depends(get_db)
) -> List[Dict[str, Any]]:
    """Lista las liquidaciones registradas para un conductor ordenadas por fecha (RF-7.8)."""
    return liquidaciones_service.listar_liquidaciones_conductor(conductor_id, db)
