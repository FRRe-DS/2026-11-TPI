"""
Endpoints del contrato oficial v1.1.0 para Medios de Pago del cliente:
/api/v1/medios-pago (RF-7.2).
"""
import uuid
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.core.contrato_utils import PaginacionParams, obtener_paginacion
from app.core.security import requerir_alcance
from app.db.session import get_db
from app.schemas.medios_pago import (
    MedioPagoCambiosV1,
    MedioPagoNuevoV1,
    MedioPagoV1,
    PaginaMediosPagoV1,
)
from app.services import medios_pago_v1

router = APIRouter(prefix="/api/v1/medios-pago", tags=["Medios de pago"])


@router.post(
    "",
    response_model=MedioPagoV1,
    response_model_exclude_none=True,
    status_code=status.HTTP_201_CREATED,
    operation_id="registrarMedioPagoV1",
    summary="Registrar un medio de pago del cliente",
)
def registrar_medio_pago_v1(
    datos: MedioPagoNuevoV1,
    response: Response,
    usuario: Dict[str, Any] = Depends(requerir_alcance("pagos:write")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Registra un medio de pago tokenizado o en efectivo para el cliente."""
    resultado = medios_pago_v1.registrar_medio_pago_v1(datos, usuario, db)
    response.headers["Location"] = f"/api/v1/medios-pago/{resultado['id']}"
    return resultado


@router.get(
    "",
    response_model=PaginaMediosPagoV1,
    response_model_exclude_none=True,
    operation_id="listarMediosPagoV1",
    summary="Listar los medios de pago",
)
def listar_medios_pago_v1(
    cliente_id: Optional[uuid.UUID] = Query(default=None),
    paginacion: PaginacionParams = Depends(obtener_paginacion),
    usuario: Dict[str, Any] = Depends(requerir_alcance("pagos:read")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Lista los medios de pago vigentes del cliente (primero el predeterminado)."""
    return medios_pago_v1.listar_medios_pago_v1(
        db=db,
        paginacion=paginacion,
        usuario=usuario,
        cliente_id=str(cliente_id) if cliente_id else None,
    )


@router.patch(
    "/{medio_pago_id}",
    response_model=MedioPagoV1,
    response_model_exclude_none=True,
    operation_id="actualizarMedioPago",
    summary="Elegir el medio predeterminado o cambiar su alias",
)
def actualizar_medio_pago_v1(
    medio_pago_id: uuid.UUID,
    datos: MedioPagoCambiosV1,
    usuario: Dict[str, Any] = Depends(requerir_alcance("pagos:write")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Actualiza el alias o marca un medio vigente como predeterminado."""
    return medios_pago_v1.actualizar_medio_pago_v1(
        str(medio_pago_id), datos, usuario, db
    )


@router.delete(
    "/{medio_pago_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="eliminarMedioPago",
    summary="Dar de baja un medio de pago",
)
def eliminar_medio_pago_v1(
    medio_pago_id: uuid.UUID,
    usuario: Dict[str, Any] = Depends(requerir_alcance("pagos:write")),
    db: Session = Depends(get_db),
) -> Response:
    """Realiza la baja lógica de un medio de pago preservando el historial financiero."""
    medios_pago_v1.eliminar_medio_pago_v1(str(medio_pago_id), usuario, db)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
