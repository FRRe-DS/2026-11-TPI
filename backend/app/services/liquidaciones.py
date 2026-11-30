import uuid
from datetime import datetime
from typing import Any, Dict, List

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.rabbitmq import publicar_evento
from app.models.liquidaciones import Liquidacion
from app.models.pagos import Pago
from app.schemas.liquidaciones import LiquidacionRequest


def _query_bloquear_liquidacion_solapada(
    conductor_id: str, desde_dt: datetime, hasta_dt: datetime
):
    """Bloquea liquidaciones activas solapadas del conductor con `FOR UPDATE` (RNF-08)."""
    return (
        select(Liquidacion)
        .where(
            Liquidacion.conductor_id == conductor_id,
            Liquidacion.estado != "fallida",
            Liquidacion.desde <= hasta_dt,
            Liquidacion.hasta >= desde_dt,
        )
        .with_for_update()
    )


def _query_bloquear_pagos_pendientes_liquidacion(
    conductor_id: str, desde_dt: datetime, hasta_dt: datetime
):
    """Bloquea con `FOR UPDATE` los pagos capturados aún no liquidados del período (RNF-08)."""
    return (
        select(Pago)
        .where(
            Pago.conductor_id == conductor_id,
            Pago.estado == "capturado",
            Pago.liquidacion_id.is_(None),
            Pago.capturado_en >= desde_dt,
            Pago.capturado_en <= hasta_dt,
        )
        .with_for_update()
    )


def crear_liquidacion(datos: LiquidacionRequest, db: Session) -> Dict[str, Any]:
    # 1. Chequeo rápido de idempotencia
    existente = db.scalar(
        select(Liquidacion).where(
            Liquidacion.idempotency_key == datos.idempotency_key
        )
    )
    if existente:
        return {
            "mensaje": "Liquidación ya registrada",
            "liquidacion": existente.to_dict(),
            "idempotency_key": datos.idempotency_key,
        }

    ahora = datetime.now()
    desde_dt = (
        datetime.fromisoformat(datos.desde)
        if isinstance(datos.desde, str)
        else datos.desde
    )
    hasta_dt = (
        datetime.fromisoformat(datos.hasta)
        if isinstance(datos.hasta, str)
        else datos.hasta
    )

    if desde_dt > hasta_dt:
        raise HTTPException(status_code=400, detail="M7_PERIODO_LIQUIDACION_INVALIDO")

    # 2. Bloqueo pesimista `FOR UPDATE` sobre liquidaciones solapadas del conductor (RNF-08)
    solapada = db.scalar(
        _query_bloquear_liquidacion_solapada(datos.conductor_id, desde_dt, hasta_dt)
    )
    if solapada:
        raise HTTPException(status_code=409, detail="M7_LIQUIDACION_PERIODO_SOLAPADO")

    # 3. Re-chequeo de idempotencia bajo la misma transacción
    existente = db.scalar(
        select(Liquidacion).where(
            Liquidacion.idempotency_key == datos.idempotency_key
        )
    )
    if existente:
        return {
            "mensaje": "Liquidación ya registrada",
            "liquidacion": existente.to_dict(),
            "idempotency_key": datos.idempotency_key,
        }

    # 4. Bloquear pagos capturados del período aún no liquidados y vincularlos atómicamente
    pagos_a_liquidar = db.scalars(
        _query_bloquear_pagos_pendientes_liquidacion(
            datos.conductor_id, desde_dt, hasta_dt
        )
    ).all()

    liquidacion = Liquidacion(
        id=str(uuid.uuid4()),
        conductor_id=datos.conductor_id,
        desde=desde_dt,
        hasta=hasta_dt,
        cantidad_viajes=datos.cantidad_viajes,
        bruto=datos.bruto,
        comision=datos.comision,
        neto=datos.neto,
        estado="pendiente",
        idempotency_key=datos.idempotency_key,
        creado_en=ahora,
        actualizado_en=ahora,
    )
    db.add(liquidacion)

    try:
        db.flush()
        for pago in pagos_a_liquidar:
            pago.liquidacion_id = liquidacion.id
            pago.actualizado_en = ahora
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        liq_concurrente = db.scalar(
            select(Liquidacion).where(
                Liquidacion.idempotency_key == datos.idempotency_key
            )
        )
        if liq_concurrente:
            return {
                "mensaje": "Liquidación ya registrada",
                "liquidacion": liq_concurrente.to_dict(),
                "idempotency_key": datos.idempotency_key,
            }
        raise HTTPException(
            status_code=409, detail="M7_CONFLICTO_CONCURRENCIA"
        ) from exc

    db.refresh(liquidacion)

    publicar_evento(
        event_type="liquidacion.generada",
        data={
            "liquidacion_id": liquidacion.id,
            "conductor_id": liquidacion.conductor_id,
            "desde": liquidacion.desde.isoformat(),
            "hasta": liquidacion.hasta.isoformat(),
            "cantidad_viajes": liquidacion.cantidad_viajes,
            "bruto": float(liquidacion.bruto),
            "comision": float(liquidacion.comision),
            "neto": float(liquidacion.neto),
            "moneda": "ARS",
            "estado": liquidacion.estado,
        },
        idempotency_key=datos.idempotency_key,
    )

    return {
        "mensaje": "Liquidación creada",
        "liquidacion": liquidacion.to_dict(),
        "idempotency_key": datos.idempotency_key,
    }


def listar_liquidaciones_conductor(
    conductor_id: str, db: Session
) -> List[Dict[str, Any]]:
    liquidaciones = db.scalars(
        select(Liquidacion)
        .where(Liquidacion.conductor_id == conductor_id)
        .order_by(Liquidacion.creado_en.desc())
    ).all()
    return [liq.to_dict() for liq in liquidaciones]
