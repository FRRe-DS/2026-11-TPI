import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.clients.pasarela import pasarela_client
from app.core.metricas import medir_operacion_pago
from app.core.rabbitmq import publicar_evento
from app.core.resiliencia import DependenciaNoDisponibleError
from app.core.trazabilidad import registrar_entidades_correlacion
from app.models.medios_pago import MedioPago
from app.models.pagos import OperacionFinanciera, Pago
from app.models.tarifas import ParametroTarifa
from app.schemas.pagos import (
    CargoCancelacionRequest,
    PagoAutorizarRequest,
    PagoCapturarRequest,
    ReintegroRequest,
)


def _obtener_operacion_idempotente(
    db: Session, idempotency_key: str
) -> Optional[OperacionFinanciera]:
    """Busca una operación financiera ya registrada para la clave de idempotencia."""
    return db.scalar(
        select(OperacionFinanciera).where(
            OperacionFinanciera.idempotency_key == idempotency_key
        )
    )


def _respuesta_idempotente(
    db: Session,
    operacion: OperacionFinanciera,
    mensaje: str,
    idempotency_key: str,
) -> Optional[Dict[str, Any]]:
    """Construye la respuesta idempotente si el pago asociado existe."""
    pago_existente = db.scalar(select(Pago).where(Pago.id == operacion.pago_id))
    if not pago_existente:
        return None
    return {
        "mensaje": mensaje,
        "pago": pago_existente.to_dict(),
        "idempotency_key": idempotency_key,
    }


def _query_bloquear_pago(pago_id: str):
    """Consulta de pago con bloqueo pesimista `FOR UPDATE` a nivel de fila (RNF-08)."""
    return select(Pago).where(Pago.id == pago_id).with_for_update()


def _query_bloquear_pago_por_viaje(viaje_id: str):
    """Consulta de pago por `viaje_id` con bloqueo pesimista `FOR UPDATE` (RNF-08)."""
    return select(Pago).where(Pago.viaje_id == viaje_id).with_for_update()


@medir_operacion_pago("autorizacion")
def autorizar_pago(datos: PagoAutorizarRequest, db: Session) -> Dict[str, Any]:
    registrar_entidades_correlacion(viaje_id=datos.viaje_id)
    # 1. Chequeo rápido de idempotencia
    existente = _obtener_operacion_idempotente(db, datos.idempotency_key)
    if existente:
        resp = _respuesta_idempotente(
            db, existente, "Operación ya procesada", datos.idempotency_key
        )
        if resp:
            return resp

    # 2. Validar medio de pago si fue provisto
    if datos.medio_pago_id:
        medio = db.scalar(select(MedioPago).where(MedioPago.id == datos.medio_pago_id))
        if not medio:
            raise HTTPException(status_code=404, detail="M7_MEDIO_PAGO_NO_ENCONTRADO")

    # 3. Verificar con bloqueo de fila si el viaje ya posee un pago registrado (evita doble cobro)
    pago_mismo_viaje = db.scalar(_query_bloquear_pago_por_viaje(datos.viaje_id))
    if pago_mismo_viaje:
        raise HTTPException(status_code=409, detail="M7_VIAJE_YA_TIENE_PAGO")

    # 3b. Consultar pasarela externa con resiliencia (si PASARELA_PAGO_URL está configurada)
    try:
        pasarela_client.autorizar(
            viaje_id=datos.viaje_id,
            cliente_id=datos.cliente_id,
            monto=datos.monto_estimado,
            idempotency_key=datos.idempotency_key,
        )
    except DependenciaNoDisponibleError:
        db.rollback()
        raise

    # 4. Crear pago y operación financiera de forma atómica con manejo de race conditions
    pago_id = str(uuid.uuid4())
    ahora = datetime.now()
    nuevo_pago = Pago(
        id=pago_id,
        viaje_id=datos.viaje_id,
        cliente_id=datos.cliente_id,
        conductor_id=datos.conductor_id,
        medio_pago_id=datos.medio_pago_id,
        tipo_vehiculo=datos.tipo_vehiculo,
        monto_estimado=datos.monto_estimado,
        monto_final=None,
        comision_pct=datos.comision_pct if datos.comision_pct is not None else 0,
        estado="autorizado",
        capturado_en=None,
        liquidacion_id=None,
        creado_en=ahora,
        actualizado_en=ahora,
    )
    db.add(nuevo_pago)

    operacion = OperacionFinanciera(
        id=str(uuid.uuid4()),
        pago_id=pago_id,
        tipo="autorizacion",
        monto=datos.monto_estimado,
        resultado="ok",
        motivo="Autorización OK",
        idempotency_key=datos.idempotency_key,
        detalle={
            "viaje_id": datos.viaje_id,
            "cliente_id": datos.cliente_id,
            "medio_pago_id": datos.medio_pago_id,
            "monto_estimado": datos.monto_estimado,
        },
        creado_en=ahora,
    )
    db.add(operacion)

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        # Race condition con misma idempotency_key -> devolver resultado idempotente
        op_concurrente = _obtener_operacion_idempotente(db, datos.idempotency_key)
        if op_concurrente:
            resp = _respuesta_idempotente(
                db, op_concurrente, "Operación ya procesada", datos.idempotency_key
            )
            if resp:
                return resp
        # Race condition por doble autorización concurrente del mismo viaje_id
        if db.scalar(select(Pago).where(Pago.viaje_id == datos.viaje_id)):
            raise HTTPException(
                status_code=409, detail="M7_VIAJE_YA_TIENE_PAGO"
            ) from exc
        raise HTTPException(
            status_code=409, detail="M7_CONFLICTO_CONCURRENCIA"
        ) from exc

    db.refresh(nuevo_pago)

    publicar_evento(
        event_type="pago.autorizado",
        data={
            "pago_id": nuevo_pago.id,
            "viaje_id": nuevo_pago.viaje_id,
            "cliente_id": nuevo_pago.cliente_id,
            "conductor_id": nuevo_pago.conductor_id,
            "medio_pago_id": nuevo_pago.medio_pago_id,
            "tipo_vehiculo": nuevo_pago.tipo_vehiculo,
            "monto_estimado": float(nuevo_pago.monto_estimado),
            "moneda": "ARS",
            "estado": nuevo_pago.estado,
        },
        idempotency_key=datos.idempotency_key,
    )

    return {
        "mensaje": "Pago autorizado",
        "pago": nuevo_pago.to_dict(),
        "idempotency_key": datos.idempotency_key,
    }


@medir_operacion_pago("captura")
def capturar_pago(datos: PagoCapturarRequest, db: Session) -> Dict[str, Any]:
    # 1. Chequeo rápido de idempotencia
    operacion_existente = _obtener_operacion_idempotente(db, datos.idempotency_key)
    if operacion_existente:
        resp = _respuesta_idempotente(
            db, operacion_existente, "Captura ya procesada", datos.idempotency_key
        )
        if resp:
            return resp

    # 2. Adquirir bloqueo pesimista `FOR UPDATE` sobre la fila del pago (RNF-08)
    pago = db.scalar(_query_bloquear_pago(datos.pago_id))
    if not pago:
        raise HTTPException(status_code=404, detail="M7_PAGO_NO_ENCONTRADO")
    registrar_entidades_correlacion(viaje_id=pago.viaje_id)

    # 3. Re-chequeo de idempotencia bajo el bloqueo (doble verificación tras esperar lock)
    operacion_existente = _obtener_operacion_idempotente(db, datos.idempotency_key)
    if operacion_existente:
        return {
            "mensaje": "Captura ya procesada",
            "pago": pago.to_dict(),
            "idempotency_key": datos.idempotency_key,
        }

    if pago.estado not in ["autorizado", "cancelado_con_cargo"]:
        raise HTTPException(
            status_code=409, detail="M7_PAGO_ESTADO_NO_PERMITE_CAPTURA"
        )

    ahora = datetime.now()
    monto_final = (
        float(datos.monto_final)
        if datos.monto_final is not None
        else float(pago.monto_estimado)
    )

    # Confirmar captura contra pasarela externa (libera lock si la dependencia falla)
    try:
        pasarela_client.capturar(
            pago_id=datos.pago_id,
            monto_final=monto_final,
            idempotency_key=datos.idempotency_key,
        )
    except DependenciaNoDisponibleError:
        db.rollback()
        raise

    # Transición atómica condicionada al estado válido (doble barrera junto con FOR UPDATE)
    resultado_update = db.execute(
        update(Pago)
        .where(
            Pago.id == datos.pago_id,
            Pago.estado.in_(["autorizado", "cancelado_con_cargo"]),
        )
        .values(
            monto_final=monto_final,
            estado="capturado",
            capturado_en=ahora,
            actualizado_en=ahora,
        )
    )
    if resultado_update.rowcount != 1:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="M7_PAGO_ESTADO_NO_PERMITE_CAPTURA"
        )

    operacion = OperacionFinanciera(
        id=str(uuid.uuid4()),
        pago_id=datos.pago_id,
        tipo="captura",
        monto=monto_final,
        resultado="ok",
        motivo="Captura exitosa",
        idempotency_key=datos.idempotency_key,
        detalle={"monto_final": monto_final, "pago_id": datos.pago_id},
        creado_en=ahora,
    )
    db.add(operacion)

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        op_concurrente = _obtener_operacion_idempotente(db, datos.idempotency_key)
        if op_concurrente:
            resp = _respuesta_idempotente(
                db, op_concurrente, "Captura ya procesada", datos.idempotency_key
            )
            if resp:
                return resp
        raise HTTPException(
            status_code=409, detail="M7_CONFLICTO_CONCURRENCIA"
        ) from exc

    db.refresh(pago)

    publicar_evento(
        event_type="pago.capturado",
        data={
            "pago_id": pago.id,
            "viaje_id": pago.viaje_id,
            "cliente_id": pago.cliente_id,
            "conductor_id": pago.conductor_id,
            "tipo_vehiculo": pago.tipo_vehiculo,
            "monto_estimado": float(pago.monto_estimado),
            "monto_final": float(pago.monto_final) if pago.monto_final is not None else float(pago.monto_estimado),
            "comision_pct": float(pago.comision_pct) if pago.comision_pct is not None else 0.0,
            "moneda": "ARS",
            "estado": pago.estado,
            "capturado_en": pago.capturado_en.isoformat() if pago.capturado_en else None,
        },
        idempotency_key=datos.idempotency_key,
    )

    return {
        "mensaje": "Pago capturado",
        "pago": pago.to_dict(),
        "idempotency_key": datos.idempotency_key,
    }


@medir_operacion_pago("cargo_cancelacion")
def cancelar_pago(datos: CargoCancelacionRequest, db: Session) -> Dict[str, Any]:
    # 1. Chequeo rápido de idempotencia
    operacion_existente = _obtener_operacion_idempotente(db, datos.idempotency_key)
    if operacion_existente:
        resp = _respuesta_idempotente(
            db,
            operacion_existente,
            "Cargo de cancelación ya registrado",
            datos.idempotency_key,
        )
        if resp:
            return resp

    # 2. Adquirir bloqueo pesimista `FOR UPDATE` sobre la fila del pago (RNF-08)
    pago = db.scalar(_query_bloquear_pago(datos.pago_id))
    if not pago:
        raise HTTPException(status_code=404, detail="M7_PAGO_NO_ENCONTRADO")
    registrar_entidades_correlacion(viaje_id=pago.viaje_id)

    # 3. Re-chequeo de idempotencia bajo el bloqueo
    operacion_existente = _obtener_operacion_idempotente(db, datos.idempotency_key)
    if operacion_existente:
        return {
            "mensaje": "Cargo de cancelación ya registrado",
            "pago": pago.to_dict(),
            "idempotency_key": datos.idempotency_key,
        }

    if pago.estado != "autorizado":
        raise HTTPException(
            status_code=409, detail="M7_PAGO_ESTADO_NO_PERMITE_CANCELACION"
        )

    param = db.scalar(
        select(ParametroTarifa).where(
            ParametroTarifa.tipo_vehiculo == pago.tipo_vehiculo
        )
    )
    cargo = float(param.cargo_cancelacion) if param else 0.0

    ahora = datetime.now()
    monto_final = (
        pago.monto_final if pago.monto_final is not None else pago.monto_estimado
    )

    # Transición atómica condicionada a estado 'autorizado' (doble barrera junto con FOR UPDATE)
    resultado_update = db.execute(
        update(Pago)
        .where(
            Pago.id == datos.pago_id,
            Pago.estado == "autorizado",
        )
        .values(
            monto_final=monto_final,
            estado="cancelado_con_cargo",
            actualizado_en=ahora,
        )
    )
    if resultado_update.rowcount != 1:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="M7_PAGO_ESTADO_NO_PERMITE_CANCELACION"
        )

    operacion = OperacionFinanciera(
        id=str(uuid.uuid4()),
        pago_id=datos.pago_id,
        tipo="cargo_cancelacion",
        monto=cargo,
        resultado="ok",
        motivo=datos.motivo,
        idempotency_key=datos.idempotency_key,
        detalle={"cargo_cancelacion": cargo, "motivo": datos.motivo},
        creado_en=ahora,
    )
    db.add(operacion)

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        op_concurrente = _obtener_operacion_idempotente(db, datos.idempotency_key)
        if op_concurrente:
            resp = _respuesta_idempotente(
                db,
                op_concurrente,
                "Cargo de cancelación ya registrado",
                datos.idempotency_key,
            )
            if resp:
                return resp
        raise HTTPException(
            status_code=409, detail="M7_CONFLICTO_CONCURRENCIA"
        ) from exc

    db.refresh(pago)

    publicar_evento(
        event_type="cargo_cancelacion.registrado",
        data={
            "pago_id": pago.id,
            "viaje_id": pago.viaje_id,
            "cliente_id": pago.cliente_id,
            "tipo_vehiculo": pago.tipo_vehiculo,
            "cargo": cargo,
            "moneda": "ARS",
            "estado": pago.estado,
            "motivo": datos.motivo,
        },
        idempotency_key=datos.idempotency_key,
    )

    return {
        "mensaje": "Cargo de cancelación registrado",
        "cargo": cargo,
        "pago": pago.to_dict(),
        "idempotency_key": datos.idempotency_key,
    }


@medir_operacion_pago("reintegro")
def reintegrar_pago(datos: ReintegroRequest, db: Session) -> Dict[str, Any]:
    # 1. Chequeo rápido de idempotencia
    operacion_existente = _obtener_operacion_idempotente(db, datos.idempotency_key)
    if operacion_existente:
        resp = _respuesta_idempotente(
            db, operacion_existente, "Reintegro ya registrado", datos.idempotency_key
        )
        if resp:
            return resp

    # 2. Adquirir bloqueo pesimista `FOR UPDATE` sobre la fila del pago (RNF-08)
    pago = db.scalar(_query_bloquear_pago(datos.pago_id))
    if not pago:
        raise HTTPException(status_code=404, detail="M7_PAGO_NO_ENCONTRADO")
    registrar_entidades_correlacion(viaje_id=pago.viaje_id)

    # 3. Re-chequeo de idempotencia bajo el bloqueo
    operacion_existente = _obtener_operacion_idempotente(db, datos.idempotency_key)
    if operacion_existente:
        return {
            "mensaje": "Reintegro ya registrado",
            "pago": pago.to_dict(),
            "idempotency_key": datos.idempotency_key,
        }

    if pago.estado == "reintegrado":
        raise HTTPException(status_code=409, detail="M7_PAGO_YA_REINTEGRADO")

    monto_total = (
        float(pago.monto_final)
        if pago.monto_final is not None
        else float(pago.monto_estimado)
    )
    monto_ya_reintegrado = float(
        db.scalar(
            select(func.coalesce(func.sum(OperacionFinanciera.monto), 0)).where(
                OperacionFinanciera.pago_id == pago.id,
                OperacionFinanciera.tipo == "reintegro",
                OperacionFinanciera.resultado == "ok",
            )
        )
        or 0
    )
    saldo_disponible = round(monto_total - monto_ya_reintegrado, 2)

    if float(datos.monto) < 0 or float(datos.monto) > saldo_disponible:
        raise HTTPException(status_code=400, detail="M7_MONTO_REINTEGRO_INVALIDO")

    # Ejecutar reintegro contra pasarela externa (libera lock si la dependencia falla)
    try:
        pasarela_client.reintegrar(
            pago_id=datos.pago_id,
            monto=float(datos.monto),
            motivo=datos.motivo,
            idempotency_key=datos.idempotency_key,
        )
    except DependenciaNoDisponibleError:
        db.rollback()
        raise

    nuevo_total_reintegrado = round(monto_ya_reintegrado + float(datos.monto), 2)
    nuevo_estado = (
        "reintegrado" if nuevo_total_reintegrado >= monto_total else "reintegrado_parcial"
    )
    ahora = datetime.now()
    pago.estado = nuevo_estado
    pago.actualizado_en = ahora

    operacion = OperacionFinanciera(
        id=str(uuid.uuid4()),
        pago_id=datos.pago_id,
        tipo="reintegro",
        monto=datos.monto,
        resultado="ok",
        motivo=datos.motivo,
        idempotency_key=datos.idempotency_key,
        detalle={"monto_reintegrado": datos.monto, "estado": nuevo_estado},
        creado_en=ahora,
    )
    db.add(operacion)

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        op_concurrente = _obtener_operacion_idempotente(db, datos.idempotency_key)
        if op_concurrente:
            resp = _respuesta_idempotente(
                db, op_concurrente, "Reintegro ya registrado", datos.idempotency_key
            )
            if resp:
                return resp
        raise HTTPException(
            status_code=409, detail="M7_CONFLICTO_CONCURRENCIA"
        ) from exc

    db.refresh(pago)

    publicar_evento(
        event_type="pago.reintegrado",
        data={
            "pago_id": pago.id,
            "viaje_id": pago.viaje_id,
            "cliente_id": pago.cliente_id,
            "monto_reintegrado": float(datos.monto),
            "monto_final": float(monto_total),
            "moneda": "ARS",
            "estado": pago.estado,
            "motivo": datos.motivo,
        },
        idempotency_key=datos.idempotency_key,
    )

    return {
        "mensaje": "Reintegro registrado",
        "pago": pago.to_dict(),
        "monto_reintegrado": datos.monto,
        "idempotency_key": datos.idempotency_key,
    }


def obtener_pago_por_viaje(viaje_id: str, db: Session) -> Dict[str, Any]:
    registrar_entidades_correlacion(viaje_id=viaje_id)
    pago = db.scalar(select(Pago).where(Pago.viaje_id == viaje_id))
    if not pago:
        raise HTTPException(status_code=404, detail="M7_PAGO_NO_ENCONTRADO")
    return pago.to_dict()


def obtener_historial_financiero(viaje_id: str, db: Session) -> List[Dict[str, Any]]:
    registrar_entidades_correlacion(viaje_id=viaje_id)
    pago = db.scalar(select(Pago).where(Pago.viaje_id == viaje_id))
    if not pago:
        raise HTTPException(status_code=404, detail="M7_PAGO_NO_ENCONTRADO")
    operaciones = db.scalars(
        select(OperacionFinanciera)
        .where(OperacionFinanciera.pago_id == pago.id)
        .order_by(OperacionFinanciera.creado_en.desc())
    ).all()
    return [op.to_dict() for op in operaciones]
