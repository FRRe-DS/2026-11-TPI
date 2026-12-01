from typing import Any, Dict, List
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.security import requerir_alcance
from app.db.session import get_db
from app.schemas.medios_pago import (
    MedioPagoCreateResponse,
    MedioPagoRequest,
    MedioPagoResponse,
)
from app.schemas.pagos import (
    CargoCancelacionRequest,
    CargoCancelacionResponse,
    OperacionFinancieraResponse,
    PagoAutorizarRequest,
    PagoCapturarRequest,
    PagoOperacionResponse,
    PagoResponse,
    ReintegroRequest,
    ReintegroResponse,
)
from app.services import medios_pago as medios_pago_service
from app.services import pagos as pagos_service

router = APIRouter(prefix="/pagos", tags=["Pagos"])


@router.post(
    "/medios",
    response_model=MedioPagoCreateResponse,
    operation_id="registrarMedioPago",
    summary="Registrar medio de pago",
    dependencies=[Depends(requerir_alcance("pagos:write"))],
)
def registrar_medio_pago(
    datos: MedioPagoRequest, db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """Registra un nuevo medio de pago asociado a un cliente (RF-7.2)."""
    return medios_pago_service.registrar_medio_pago(datos, db)


@router.get(
    "/medios/{cliente_id}",
    response_model=List[MedioPagoResponse],
    operation_id="listarMediosPago",
    summary="Listar medios de pago de un cliente",
    dependencies=[Depends(requerir_alcance("pagos:read"))],
)
def listar_medios_pago(
    cliente_id: str, db: Session = Depends(get_db)
) -> List[Dict[str, Any]]:
    """Lista todos los medios de pago asociados a un cliente (RF-7.2)."""
    return medios_pago_service.listar_medios_pago(cliente_id, db)


@router.post(
    "/autorizar",
    response_model=PagoOperacionResponse,
    operation_id="autorizarPago",
    summary="Autorizar pago de un viaje",
    dependencies=[Depends(requerir_alcance("pagos:write"))],
)
def autorizar_pago(
    datos: PagoAutorizarRequest, db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """Autoriza un pago para un viaje respetando la idempotencia por `idempotency_key` (RF-7.3, RF-7.6)."""
    return pagos_service.autorizar_pago(datos, db)


@router.post(
    "/capturar",
    response_model=PagoOperacionResponse,
    operation_id="capturarPago",
    summary="Capturar un pago autorizado",
    dependencies=[Depends(requerir_alcance("pagos:write"))],
)
def capturar_pago(
    datos: PagoCapturarRequest, db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """Captura un pago previamente autorizado confirmando el monto final (RF-7.3, RF-7.6)."""
    return pagos_service.capturar_pago(datos, db)


@router.post(
    "/cancelar",
    response_model=CargoCancelacionResponse,
    operation_id="cancelarPago",
    summary="Registrar cargo de cancelación",
    dependencies=[Depends(requerir_alcance("pagos:write"))],
)
def cancelar_pago(
    datos: CargoCancelacionRequest, db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """Registra el cargo de cancelación cuando corresponda según las reglas de negocio (RF-7.4, RF-7.6)."""
    return pagos_service.cancelar_pago(datos, db)


@router.post(
    "/reintegrar",
    response_model=ReintegroResponse,
    operation_id="reintegrarPago",
    summary="Registrar reintegro total o parcial",
    dependencies=[Depends(requerir_alcance("pagos:write"))],
)
def reintegrar_pago(
    datos: ReintegroRequest, db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """Registra un reintegro total o parcial tras una cancelación o ajuste posterior (RF-7.5, RF-7.6)."""
    return pagos_service.reintegrar_pago(datos, db)


@router.get(
    "/{viaje_id}",
    response_model=PagoResponse,
    operation_id="obtenerPagoPorViaje",
    summary="Consultar pago de un viaje",
    dependencies=[Depends(requerir_alcance("pagos:read"))],
)
def obtener_pago_por_viaje(
    viaje_id: str, db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """Obtiene el estado y datos del pago correspondiente a un viaje (RF-7.7)."""
    return pagos_service.obtener_pago_por_viaje(viaje_id, db)


@router.get(
    "/{viaje_id}/historial",
    response_model=List[OperacionFinancieraResponse],
    operation_id="obtenerHistorialFinanciero",
    summary="Consultar historial financiero de un viaje",
    dependencies=[Depends(requerir_alcance("pagos:read"))],
)
def historial_financiero(
    viaje_id: str, db: Session = Depends(get_db)
) -> List[Dict[str, Any]]:
    """Obtiene el historial de operaciones financieras registradas para un viaje (RF-7.7)."""
    return pagos_service.obtener_historial_financiero(viaje_id, db)
