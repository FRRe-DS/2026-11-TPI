"""
Endpoints del contrato oficial para el dominio Tarifas: /api/v1/tarifas/... (Etapa 2).
"""
import uuid
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.core.contrato_utils import PaginacionParams, obtener_paginacion
from app.core.security import requerir_alcance
from app.db.session import get_db
from app.schemas.tarifas import (
    EstimacionNuevaV1,
    EstimacionV1,
    PaginaReglasV1,
    ReglaTarifaCambiosV1,
    ReglaTarifaNuevaV1,
    ReglaTarifaV1,
    TarifaFinalNuevaV1,
    TarifaFinalV1,
)
from app.services import tarifas_v1

router = APIRouter(prefix="/api/v1/tarifas", tags=["Tarifas"])


@router.post(
    "/estimaciones",
    response_model=EstimacionV1,
    operation_id="estimarTarifaV1",
    summary="Estimar la tarifa de un viaje",
    dependencies=[Depends(requerir_alcance("tarifas:read"))],
)
def estimar_tarifa_v1(
    datos: EstimacionNuevaV1,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Calcula la estimación de tarifa con la regla activa (sin persistir)."""
    return tarifas_v1.estimar_tarifa_v1(datos, db)


@router.post(
    "/viajes/{viaje_id}/tarifa-final",
    response_model=TarifaFinalV1,
    status_code=status.HTTP_201_CREATED,
    operation_id="calcularTarifaFinal",
    summary="Calcular y registrar la tarifa final de un viaje terminado",
    dependencies=[Depends(requerir_alcance("tarifas:write", solo_operador_o_servicio=True))],
)
def calcular_tarifa_final_v1(
    viaje_id: uuid.UUID,
    datos: TarifaFinalNuevaV1,
    response: Response,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Calcula y registra la tarifa final única de un viaje terminado."""
    viaje_str = str(viaje_id)
    resultado = tarifas_v1.calcular_tarifa_final_v1(viaje_str, datos, db)
    response.headers["Location"] = f"/api/v1/tarifas/viajes/{viaje_str}/tarifa-final"
    return resultado


@router.get(
    "/viajes/{viaje_id}/tarifa-final",
    response_model=TarifaFinalV1,
    operation_id="obtenerTarifaFinal",
    summary="Consultar la tarifa final de un viaje",
    dependencies=[Depends(requerir_alcance("tarifas:read"))],
)
def obtener_tarifa_final_v1(
    viaje_id: uuid.UUID,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Consulta la tarifa final registrada para un viaje."""
    return tarifas_v1.obtener_tarifa_final_v1(str(viaje_id), db)


@router.get(
    "/reglas",
    response_model=PaginaReglasV1,
    operation_id="listarReglas",
    summary="Listar las reglas de tarifa",
    dependencies=[Depends(requerir_alcance("tarifas:read"))],
)
def listar_reglas_v1(
    tipo_vehiculo: Optional[Literal["auto", "moto"]] = Query(default=None),
    solo_activas: bool = Query(default=False),
    paginacion: PaginacionParams = Depends(obtener_paginacion),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Lista las reglas de tarifa paginadas."""
    return tarifas_v1.listar_reglas_v1(
        db=db,
        paginacion=paginacion,
        tipo_vehiculo=tipo_vehiculo,
        solo_activas=solo_activas,
    )


@router.post(
    "/reglas",
    response_model=ReglaTarifaV1,
    status_code=status.HTTP_201_CREATED,
    operation_id="crearRegla",
    summary="Crear una regla de tarifa",
    dependencies=[Depends(requerir_alcance("tarifas:write", solo_operador_o_servicio=True))],
)
def crear_regla_v1(
    datos: ReglaTarifaNuevaV1,
    response: Response,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Crea una nueva regla de tarifa."""
    resultado = tarifas_v1.crear_regla_v1(datos, db)
    response.headers["Location"] = f"/api/v1/tarifas/reglas/{resultado['id']}"
    return resultado


@router.get(
    "/reglas/{regla_id}",
    response_model=ReglaTarifaV1,
    operation_id="obtenerRegla",
    summary="Consultar una regla de tarifa",
    dependencies=[Depends(requerir_alcance("tarifas:read"))],
)
def obtener_regla_v1(
    regla_id: uuid.UUID,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Consulta una regla de tarifa por ID."""
    return tarifas_v1.obtener_regla_v1(str(regla_id), db)


@router.patch(
    "/reglas/{regla_id}",
    response_model=ReglaTarifaV1,
    operation_id="actualizarRegla",
    summary="Modificar una regla de tarifa",
    dependencies=[Depends(requerir_alcance("tarifas:write", solo_operador_o_servicio=True))],
)
def actualizar_regla_v1(
    regla_id: uuid.UUID,
    datos: ReglaTarifaCambiosV1,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Actualiza parcialmente una regla de tarifa."""
    return tarifas_v1.actualizar_regla_v1(str(regla_id), datos, db)
