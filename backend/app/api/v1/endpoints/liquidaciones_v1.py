"""
Endpoints del contrato oficial para Liquidaciones y Saldos:
/api/v1/liquidaciones/... (Etapa 4).
"""
import uuid
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.core.contrato_utils import PaginacionParams, obtener_paginacion
from app.core.security import requerir_alcance
from app.db.session import get_db
from app.schemas.liquidaciones import (
    LiquidacionNuevaV1,
    LiquidacionV1,
    PaginaLiquidacionesV1,
    SaldoV1,
    TransferenciaNuevaV1,
)
from app.services import liquidaciones_v1

router = APIRouter(prefix="/api/v1/liquidaciones", tags=["Liquidaciones"])


@router.post(
    "",
    response_model=LiquidacionV1,
    status_code=status.HTTP_201_CREATED,
    operation_id="generarLiquidacion",
    summary="Generar la liquidación de un beneficiario",
    dependencies=[
        Depends(requerir_alcance("liquidaciones:write", solo_operador_o_servicio=True))
    ],
)
def generar_liquidacion_v1(
    datos: LiquidacionNuevaV1,
    response: Response,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Genera una liquidación agrupando pagos aprobados del beneficiario en el período."""
    resultado = liquidaciones_v1.generar_liquidacion_v1(datos, db)
    response.headers["Location"] = f"/api/v1/liquidaciones/{resultado['id']}"
    return resultado


@router.get(
    "",
    response_model=PaginaLiquidacionesV1,
    operation_id="listarLiquidaciones",
    summary="Listar liquidaciones",
)
def listar_liquidaciones_v1(
    beneficiario_id: Optional[uuid.UUID] = Query(default=None),
    estado: Optional[Literal["pendiente", "transferida", "anulada"]] = Query(default=None),
    paginacion: PaginacionParams = Depends(obtener_paginacion),
    usuario: Dict[str, Any] = Depends(requerir_alcance("liquidaciones:read")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Lista las liquidaciones paginadas con filtro por beneficiario o estado."""
    return liquidaciones_v1.listar_liquidaciones_v1(
        db=db,
        paginacion=paginacion,
        usuario=usuario,
        beneficiario_id=str(beneficiario_id) if beneficiario_id else None,
        estado=estado,
    )


@router.get(
    "/saldos/{beneficiario_id}",
    response_model=SaldoV1,
    operation_id="obtenerSaldo",
    summary="Consultar el saldo de un beneficiario",
)
def obtener_saldo_v1(
    beneficiario_id: uuid.UUID,
    usuario: Dict[str, Any] = Depends(requerir_alcance("liquidaciones:read")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Consulta el saldo pendiente de liquidar, liquidado pendiente y transferido."""
    return liquidaciones_v1.obtener_saldo_v1(str(beneficiario_id), usuario, db)


@router.get(
    "/{liquidacion_id}",
    response_model=LiquidacionV1,
    operation_id="obtenerLiquidacion",
    summary="Consultar una liquidación",
)
def obtener_liquidacion_v1(
    liquidacion_id: uuid.UUID,
    usuario: Dict[str, Any] = Depends(requerir_alcance("liquidaciones:read")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Consulta una liquidación por ID."""
    return liquidaciones_v1.obtener_liquidacion_v1(str(liquidacion_id), usuario, db)


@router.post(
    "/{liquidacion_id}/transferencia",
    response_model=LiquidacionV1,
    operation_id="confirmarTransferencia",
    summary="Registrar la transferencia al beneficiario",
    dependencies=[
        Depends(requerir_alcance("liquidaciones:write", solo_operador_o_servicio=True))
    ],
)
def confirmar_transferencia_v1(
    liquidacion_id: uuid.UUID,
    datos: TransferenciaNuevaV1,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Registra la transferencia al beneficiario cambiando el estado a transferida."""
    return liquidaciones_v1.confirmar_transferencia_v1(str(liquidacion_id), datos, db)


@router.post(
    "/{liquidacion_id}/anulacion",
    response_model=LiquidacionV1,
    operation_id="anularLiquidacion",
    summary="Anular una liquidación pendiente",
    dependencies=[
        Depends(requerir_alcance("liquidaciones:write", solo_operador_o_servicio=True))
    ],
)
def anular_liquidacion_v1(
    liquidacion_id: uuid.UUID,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Anula una liquidación pendiente y libera sus pagos asociados."""
    return liquidaciones_v1.anular_liquidacion_v1(str(liquidacion_id), db)
