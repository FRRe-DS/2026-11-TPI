"""
Endpoints del contrato oficial para Pagos, Webhook, Cancelaciones y Reembolsos:
/api/v1/pagos/... y /api/v1/cargos-cancelacion (Etapa 3).
"""
import uuid
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Depends, Query, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.core.contrato_utils import (
    PaginacionParams,
    exigir_idempotency_key,
    obtener_paginacion,
)
from app.core.security import requerir_alcance, validar_webhook_secret
from app.db.session import get_db
from app.schemas.pagos import (
    AvisoPasarelaV1,
    CargoCancelacionNuevoV1,
    PaginaMovimientosV1,
    PaginaPagosV1,
    PaginaReembolsosV1,
    PagoNuevoV1,
    PagoV1,
    ReembolsoNuevoV1,
    ReembolsoV1,
)
from app.services import pagos_v1

router = APIRouter(prefix="/api/v1", tags=["Pagos"])


@router.post(
    "/pagos",
    response_model=PagoV1,
    status_code=status.HTTP_201_CREATED,
    operation_id="crearPago",
    summary="Registrar el pago de un viaje",
)
def crear_pago_v1(
    datos: PagoNuevoV1,
    response: Response,
    idempotency_key: str = Depends(exigir_idempotency_key),
    usuario: Dict[str, Any] = Depends(
        requerir_alcance("pagos:write", solo_operador_o_servicio=True)
    ),
    db: Session = Depends(get_db),
) -> Any:
    """Registra el pago de un viaje validando el monto contra su tarifa final."""
    resultado = pagos_v1.crear_pago_v1(datos, idempotency_key, usuario, db)
    if isinstance(resultado, JSONResponse):
        return resultado
    response.headers["Location"] = f"/api/v1/pagos/{resultado['id']}"
    return resultado


@router.get(
    "/pagos",
    response_model=PaginaPagosV1,
    operation_id="listarPagos",
    summary="Listar pagos",
)
def listar_pagos_v1(
    viaje_id: Optional[uuid.UUID] = Query(default=None),
    cliente_id: Optional[uuid.UUID] = Query(default=None),
    beneficiario_id: Optional[uuid.UUID] = Query(default=None),
    estado: Optional[
        Literal["pendiente", "aprobado", "rechazado", "reembolsado", "reembolsado_parcial"]
    ] = Query(default=None),
    paginacion: PaginacionParams = Depends(obtener_paginacion),
    usuario: Dict[str, Any] = Depends(requerir_alcance("pagos:read")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Lista pagos paginados con filtros opcionales."""
    return pagos_v1.listar_pagos_v1(
        db=db,
        paginacion=paginacion,
        usuario=usuario,
        viaje_id=str(viaje_id) if viaje_id else None,
        cliente_id=str(cliente_id) if cliente_id else None,
        beneficiario_id=str(beneficiario_id) if beneficiario_id else None,
        estado=estado,
    )


@router.post(
    "/pagos/webhooks/pasarela",
    response_model=PagoV1,
    operation_id="webhookPasarela",
    summary="Recibir el resultado que informa la pasarela",
    dependencies=[Depends(validar_webhook_secret)],
)
def webhook_pasarela_v1(
    datos: AvisoPasarelaV1,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Recibe el aviso de aprobación o rechazo desde la pasarela de pago."""
    return pagos_v1.procesar_webhook_pasarela_v1(datos, db)


@router.get(
    "/pagos/{pago_id}",
    response_model=PagoV1,
    operation_id="obtenerPago",
    summary="Consultar un pago",
)
def obtener_pago_v1(
    pago_id: uuid.UUID,
    usuario: Dict[str, Any] = Depends(requerir_alcance("pagos:read")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Consulta un pago por ID."""
    return pagos_v1.obtener_pago_v1(str(pago_id), usuario, db)


@router.get(
    "/pagos/{pago_id}/movimientos",
    response_model=PaginaMovimientosV1,
    operation_id="listarMovimientos",
    summary="Historial de un pago",
)
def listar_movimientos_v1(
    pago_id: uuid.UUID,
    paginacion: PaginacionParams = Depends(obtener_paginacion),
    usuario: Dict[str, Any] = Depends(requerir_alcance("pagos:read")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Lista los movimientos auditables de un pago."""
    return pagos_v1.listar_movimientos_v1(str(pago_id), paginacion, usuario, db)


@router.post(
    "/cargos-cancelacion",
    response_model=PagoV1,
    status_code=status.HTTP_201_CREATED,
    operation_id="registrarCargoCancelacion",
    summary="Registrar el cargo fijo por una cancelación",
)
def registrar_cargo_cancelacion_v1(
    datos: CargoCancelacionNuevoV1,
    response: Response,
    idempotency_key: str = Depends(exigir_idempotency_key),
    usuario: Dict[str, Any] = Depends(
        requerir_alcance("pagos:write", solo_operador_o_servicio=True)
    ),
    db: Session = Depends(get_db),
) -> Any:
    """Registra el cargo fijo por cancelación con tarjeta o billetera virtual."""
    resultado = pagos_v1.registrar_cargo_cancelacion_v1(
        datos, idempotency_key, usuario, db
    )
    if isinstance(resultado, JSONResponse):
        return resultado
    response.headers["Location"] = f"/api/v1/pagos/{resultado['id']}"
    return resultado


@router.post(
    "/pagos/{pago_id}/reembolsos",
    response_model=ReembolsoV1,
    status_code=status.HTTP_201_CREATED,
    operation_id="reembolsarPago",
    summary="Reembolsar todo o parte de un pago",
)
def reembolsar_pago_v1(
    pago_id: uuid.UUID,
    datos: ReembolsoNuevoV1,
    response: Response,
    idempotency_key: str = Depends(exigir_idempotency_key),
    usuario: Dict[str, Any] = Depends(
        requerir_alcance("pagos:write", solo_operador_o_servicio=True)
    ),
    db: Session = Depends(get_db),
) -> Any:
    """Registra un reembolso total o parcial de un pago aprobado."""
    pago_str = str(pago_id)
    resultado = pagos_v1.reembolsar_pago_v1(
        pago_str, datos, idempotency_key, usuario, db
    )
    if isinstance(resultado, JSONResponse):
        return resultado
    response.headers["Location"] = f"/api/v1/pagos/{pago_str}/reembolsos"
    return resultado


@router.get(
    "/pagos/{pago_id}/reembolsos",
    response_model=PaginaReembolsosV1,
    operation_id="listarReembolsos",
    summary="Listar los reembolsos de un pago",
)
def listar_reembolsos_v1(
    pago_id: uuid.UUID,
    paginacion: PaginacionParams = Depends(obtener_paginacion),
    usuario: Dict[str, Any] = Depends(requerir_alcance("pagos:read")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Lista los reembolsos registrados para un pago."""
    return pagos_v1.listar_reembolsos_v1(str(pago_id), paginacion, usuario, db)
