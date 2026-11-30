from typing import Any, Dict, List
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.security import requerir_alcance
from app.db.session import get_db
from app.schemas.tarifas import (
    EstimacionRequest,
    EstimacionResponse,
    ParametroTarifaResponse,
)
from app.services.tarifas import calcular_estimacion_tarifa, obtener_todos_los_parametros

router = APIRouter(prefix="/tarifas", tags=["Tarifas"])


@router.get(
    "/parametros",
    response_model=List[ParametroTarifaResponse],
    operation_id="obtenerParametrosTarifa",
    summary="Obtener parámetros de tarificación",
    dependencies=[Depends(requerir_alcance("tarifas:read"))],
)
def obtener_parametros(db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    """Obtiene los parámetros actuales de tarificación configurados en la base de datos."""
    return obtener_todos_los_parametros(db)


@router.post(
    "/estimar",
    response_model=EstimacionResponse,
    operation_id="estimarTarifa",
    summary="Estimar tarifa de un viaje",
    dependencies=[Depends(requerir_alcance("tarifas:read"))],
)
def estimar_tarifa(
    datos: EstimacionRequest, db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """Calcula la estimación de la tarifa según el tipo de vehículo, distancia y tiempo (RF-7.1)."""
    return calcular_estimacion_tarifa(datos, db)
