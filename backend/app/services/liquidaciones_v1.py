"""
Lógica de negocio para el dominio Liquidaciones y Saldos
del contrato oficial /api/v1/liquidaciones/... (Etapa 4).

Integra:
- Bloqueos pesimistas FOR UPDATE (RNF-08).
- Publicación de eventos asíncronos en RabbitMQ (RNF-10).
- Control de dueño CONDUCTOR (RF-1.3).
"""
import uuid
from datetime import datetime, time
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.contrato_utils import PaginacionParams, construir_pagina
from app.core.errors import ProblemaDominioError
from app.core.rabbitmq import publicar_evento, publicar_evento_m8
from app.core.security import es_rol_restringido, verificar_dueno_recurso
from app.core.trazabilidad import obtener_contexto_correlacion
from app.models.liquidaciones import LiquidacionContrato
from app.models.pagos import PagoContrato
from app.schemas.liquidaciones import LiquidacionNuevaV1, TransferenciaNuevaV1

COMISION_PLATAFORMA_PCT = Decimal("0.20")


def _redondear(valor: Decimal) -> Decimal:
    return valor.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def generar_liquidacion_v1(
    datos: LiquidacionNuevaV1, db: Session
) -> Dict[str, Any]:
    """Calcula y genera una liquidación agrupando pagos aprobados del período con FOR UPDATE."""
    if datos.periodo_hasta < datos.periodo_desde:
        raise ProblemaDominioError(
            status=422,
            title="Período de liquidación inválido",
            detail="periodo_hasta no puede ser anterior a periodo_desde.",
            tipo="/errores/periodo-invalido",
        )

    beneficiario_str = str(datos.beneficiario_id)
    inicio_dt = datetime.combine(datos.periodo_desde, time.min)
    fin_dt = datetime.combine(datos.periodo_hasta, time.max)

    pagos = db.scalars(
        select(PagoContrato)
        .where(
            PagoContrato.concepto == "viaje",
            PagoContrato.beneficiario_id == beneficiario_str,
            PagoContrato.estado.in_(("aprobado", "reembolsado_parcial")),
            PagoContrato.liquidacion_id.is_(None),
            PagoContrato.creado_en >= inicio_dt,
            PagoContrato.creado_en <= fin_dt,
        )
        .order_by(PagoContrato.creado_en.asc(), PagoContrato.id.asc())
        .with_for_update()
    ).all()

    if not pagos:
        raise ProblemaDominioError(
            status=422,
            title="No hay pagos para liquidar en el período",
            detail=f"El beneficiario '{beneficiario_str}' no posee pagos pendientes de liquidación en ese rango.",
            tipo="/errores/sin-pagos-para-liquidar",
        )

    monto_bruto = Decimal("0.00")
    cobrado_en_efectivo = Decimal("0.00")
    pago_ids = []

    for pago in pagos:
        neto_pago = _redondear(
            Decimal(str(pago.monto)) - Decimal(str(pago.monto_reembolsado))
        )
        monto_bruto += neto_pago
        if pago.metodo == "efectivo":
            cobrado_en_efectivo += neto_pago
        pago_ids.append(pago.id)

    monto_bruto = _redondear(monto_bruto)
    cobrado_en_efectivo = _redondear(cobrado_en_efectivo)
    comision_plataforma = _redondear(monto_bruto * COMISION_PLATAFORMA_PCT)
    monto_neto = _redondear(monto_bruto - comision_plataforma - cobrado_en_efectivo)

    ahora = datetime.now()
    liquidacion = LiquidacionContrato(
        id=str(uuid.uuid4()),
        beneficiario_id=beneficiario_str,
        periodo_desde=datos.periodo_desde,
        periodo_hasta=datos.periodo_hasta,
        pago_ids=pago_ids,
        monto_bruto=monto_bruto,
        comision_plataforma=comision_plataforma,
        cobrado_en_efectivo=cobrado_en_efectivo,
        monto_neto=monto_neto,
        moneda="ARS",
        estado="pendiente",
        referencia_transferencia=None,
        creada_en=ahora,
        actualizada_en=ahora,
    )
    db.add(liquidacion)
    db.flush()

    for pago in pagos:
        pago.liquidacion_id = liquidacion.id
        pago.actualizado_en = ahora

    db.commit()
    db.refresh(liquidacion)

    publicar_evento(
        event_type="liquidacion.generada",
        data={
            "liquidacion_id": liquidacion.id,
            "beneficiario_id": liquidacion.beneficiario_id,
            "cantidad_pagos": len(pago_ids),
            "monto_bruto": float(monto_bruto),
            "comision_plataforma": float(comision_plataforma),
            "cobrado_en_efectivo": float(cobrado_en_efectivo),
            "monto_neto": float(monto_neto),
        },
        correlation_id=obtener_contexto_correlacion().get("correlation_id"),
        idempotency_key=f"liq-{liquidacion.id}",
    )

    return liquidacion.to_dict()


def listar_liquidaciones_v1(
    db: Session,
    paginacion: PaginacionParams,
    usuario: Dict[str, Any],
    beneficiario_id: Optional[str] = None,
    estado: Optional[str] = None,
) -> Dict[str, Any]:
    """Lista liquidaciones paginadas con control de propiedad para CONDUCTOR."""
    filtros = []
    if es_rol_restringido(usuario, "CONDUCTOR"):
        sub = str(usuario.get("sub") or "")
        if beneficiario_id is not None and beneficiario_id != sub:
            verificar_dueno_recurso(usuario, beneficiario_id, "CONDUCTOR")
        filtros.append(LiquidacionContrato.beneficiario_id == sub)
    elif beneficiario_id is not None:
        filtros.append(LiquidacionContrato.beneficiario_id == beneficiario_id)

    if estado is not None:
        filtros.append(LiquidacionContrato.estado == estado)

    total = int(
        db.scalar(
            select(func.count()).select_from(LiquidacionContrato).where(*filtros)
        )
        or 0
    )
    items = db.scalars(
        select(LiquidacionContrato)
        .where(*filtros)
        .order_by(LiquidacionContrato.creada_en.desc(), LiquidacionContrato.id.asc())
        .offset(paginacion.offset)
        .limit(paginacion.size)
    ).all()

    return construir_pagina(
        items=[liq.to_dict() for liq in items],
        total_elementos=total,
        page=paginacion.page,
        size=paginacion.size,
    )


def obtener_saldo_v1(
    beneficiario_id: str, usuario: Dict[str, Any], db: Session
) -> Dict[str, Any]:
    """Consulta el saldo pendiente de liquidar, pendiente de transferir y total transferido."""
    verificar_dueno_recurso(usuario, beneficiario_id, "CONDUCTOR")

    pagos_pendientes = db.scalars(
        select(PagoContrato).where(
            PagoContrato.concepto == "viaje",
            PagoContrato.beneficiario_id == beneficiario_id,
            PagoContrato.estado.in_(("aprobado", "reembolsado_parcial")),
            PagoContrato.liquidacion_id.is_(None),
        )
    ).all()
    saldo_pendiente_liquidar = _redondear(
        sum(
            (
                Decimal(str(p.monto)) - Decimal(str(p.monto_reembolsado))
                for p in pagos_pendientes
            ),
            Decimal("0.00"),
        )
    )

    liquidaciones = db.scalars(
        select(LiquidacionContrato).where(
            LiquidacionContrato.beneficiario_id == beneficiario_id
        )
    ).all()

    liquidado_pendiente_transferir = _redondear(
        sum(
            (
                Decimal(str(liq.monto_neto))
                for liq in liquidaciones
                if liq.estado == "pendiente"
            ),
            Decimal("0.00"),
        )
    )
    total_transferido = _redondear(
        sum(
            (
                Decimal(str(liq.monto_neto))
                for liq in liquidaciones
                if liq.estado == "transferida"
            ),
            Decimal("0.00"),
        )
    )

    return {
        "beneficiario_id": beneficiario_id,
        "saldo_pendiente_liquidar": float(saldo_pendiente_liquidar),
        "liquidado_pendiente_transferir": float(liquidado_pendiente_transferir),
        "total_transferido": float(total_transferido),
        "moneda": "ARS",
    }


def obtener_liquidacion_v1(
    liquidacion_id: str, usuario: Dict[str, Any], db: Session
) -> Dict[str, Any]:
    """Consulta una liquidación por ID verificando propiedad para CONDUCTOR."""
    liq = db.scalar(
        select(LiquidacionContrato).where(LiquidacionContrato.id == liquidacion_id)
    )
    if liq is None:
        raise StarletteHTTPException(status_code=404, detail="Liquidación no encontrada.")
    verificar_dueno_recurso(usuario, liq.beneficiario_id, "CONDUCTOR")
    return liq.to_dict()


def confirmar_transferencia_v1(
    liquidacion_id: str, datos: TransferenciaNuevaV1, db: Session
) -> Dict[str, Any]:
    """Pasa una liquidación pendiente a transferida con bloqueo FOR UPDATE."""
    liq = db.scalar(
        select(LiquidacionContrato)
        .where(LiquidacionContrato.id == liquidacion_id)
        .with_for_update()
    )
    if liq is None:
        raise StarletteHTTPException(status_code=404, detail="Liquidación no encontrada.")

    if liq.estado != "pendiente":
        raise ProblemaDominioError(
            status=409,
            title="La liquidación no admite transferencia",
            detail=f"Solo se pueden transferir liquidaciones en estado 'pendiente' (actual: '{liq.estado}').",
            tipo="/errores/estado-invalido",
        )

    liq.estado = "transferida"
    liq.referencia_transferencia = datos.referencia_transferencia
    liq.actualizada_en = datetime.now()
    db.commit()
    db.refresh(liq)

    corr_id = obtener_contexto_correlacion().get("correlation_id")
    idemp_transf = f"liq-transf-{liq.id}"
    publicar_evento(
        event_type="liquidacion.transferida",
        data={
            "liquidacion_id": liq.id,
            "beneficiario_id": liq.beneficiario_id,
            "monto_neto": float(liq.monto_neto),
            "referencia_transferencia": liq.referencia_transferencia,
        },
        correlation_id=corr_id,
        idempotency_key=idemp_transf,
    )
    pago_referencia_id = str(liq.pago_ids[0]) if liq.pago_ids else str(liq.id)
    publicar_evento_m8(
        tipo="LIQUIDACION_TRANSFERIDA",
        pago_id=pago_referencia_id,
        destinatarios=[{"usuarioId": liq.beneficiario_id, "rol": "CONDUCTOR"}],
        monto=max(0.0, float(liq.monto_neto)),
        moneda=liq.moneda,
        motivo=f"Liquidación transferida (ref: {liq.referencia_transferencia})",
        idempotency_key=idemp_transf,
        correlation_id=corr_id,
    )

    return liq.to_dict()


def anular_liquidacion_v1(liquidacion_id: str, db: Session) -> Dict[str, Any]:
    """Anula una liquidación pendiente y libera sus pagos con FOR UPDATE."""
    liq = db.scalar(
        select(LiquidacionContrato)
        .where(LiquidacionContrato.id == liquidacion_id)
        .with_for_update()
    )
    if liq is None:
        raise StarletteHTTPException(status_code=404, detail="Liquidación no encontrada.")

    if liq.estado != "pendiente":
        raise ProblemaDominioError(
            status=409,
            title="La liquidación no admite anulación",
            detail=f"Solo se pueden anular liquidaciones en estado 'pendiente' (actual: '{liq.estado}').",
            tipo="/errores/estado-invalido",
        )

    pagos_asociados = db.scalars(
        select(PagoContrato)
        .where(PagoContrato.liquidacion_id == liq.id)
        .with_for_update()
    ).all()

    ahora = datetime.now()
    for pago in pagos_asociados:
        pago.liquidacion_id = None
        pago.actualizado_en = ahora

    liq.estado = "anulada"
    liq.actualizada_en = ahora
    db.commit()
    db.refresh(liq)

    publicar_evento(
        event_type="liquidacion.anulada",
        data={
            "liquidacion_id": liq.id,
            "beneficiario_id": liq.beneficiario_id,
            "pagos_liberados": [p.id for p in pagos_asociados],
        },
        correlation_id=obtener_contexto_correlacion().get("correlation_id"),
        idempotency_key=f"liq-anul-{liq.id}",
    )

    return liq.to_dict()
