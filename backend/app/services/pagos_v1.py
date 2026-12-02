"""
Lógica de negocio para el dominio Pagos, Webhook, Cancelaciones y Reembolsos
del contrato oficial /api/v1/... (Etapa 3).

Integra:
- Idempotencia por header Idempotency-Key + SHA-256 (contrato_utils).
- Bloqueos pesimistas FOR UPDATE (RNF-08).
- Cliente resiliente hacia pasarela externa (RNF-13).
- Publicación de eventos asíncronos en RabbitMQ (RNF-10).
- Control de dueño CLIENTE (RF-1.3) y métricas OpenTelemetry.
"""
import hashlib
import hmac
import uuid
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, Optional, Union

from fastapi.responses import JSONResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.clients.consorcio import reservas_m9_client, viajes_m6_client
from app.clients.pasarela import pasarela_client, traducir_estado_mercadopago
from app.core.contrato_utils import (
    PaginacionParams,
    calcular_hash_cuerpo,
    completar_idempotencia,
    construir_pagina,
    reservar_idempotencia,
)
from app.core.errors import ProblemaDominioError
from app.core.metricas import medir_operacion_pago
from app.core.rabbitmq import publicar_evento, publicar_evento_m8
from app.core.trazabilidad import registrar_entidades_correlacion
from app.core.security import es_rol_restringido, verificar_dueno_recurso
from app.core.trazabilidad import obtener_contexto_correlacion
from app.models.idempotencia import ClaveIdempotencia
from app.models.pagos import MovimientoPago, PagoContrato, Reembolso
from app.models.tarifas import TarifaFinal
from app.schemas.pagos import (
    AvisoPasarelaV1,
    CargoCancelacionNuevoV1,
    PagoNuevoV1,
    ReembolsoNuevoV1,
)
from app.services.medios_pago_v1 import (
    obtener_token_pasarela_activo,
    resolver_metodo_cargo_cancelacion,
    resolver_metodo_pago_viaje,
)
from app.services.tarifas_v1 import obtener_regla_activa_dict


def _redondear(valor: Decimal) -> Decimal:
    return valor.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _token_para_pasarela(
    cliente_id: str, metodo: str, db: Session
) -> Optional[str]:
    """
    Con Mercado Pago, devuelve el token del medio vigente del cliente para `metodo`;
    si no tiene uno tokenizado, responde 422. En los demás modos no hace falta.
    """
    if not pasarela_client.es_mercadopago:
        return None
    token = obtener_token_pasarela_activo(cliente_id, metodo, db)
    if token is None:
        db.rollback()
        raise ProblemaDominioError(
            status=422,
            title="Medio de pago tokenizado requerido",
            detail=(
                f"El cliente no tiene un medio '{metodo}' vigente con token de la "
                "pasarela para cobrar con Mercado Pago."
            ),
            tipo="/errores/medio-pago-requerido",
        )
    return token


@medir_operacion_pago("pago_v1")
def crear_pago_v1(
    datos: PagoNuevoV1,
    idempotency_key: str,
    usuario: Dict[str, Any],
    db: Session,
) -> Union[Dict[str, Any], JSONResponse]:
    """Registra el pago de un viaje validando el monto contra TarifaFinal."""
    registrar_entidades_correlacion(viaje_id=str(datos.viaje_id))
    request_hash = calcular_hash_cuerpo(datos)
    respuesta_previa = reservar_idempotencia(
        db=db,
        modelo_idempotencia=ClaveIdempotencia,
        clave=idempotency_key,
        endpoint="POST /api/v1/pagos",
        request_hash=request_hash,
    )
    if respuesta_previa is not None:
        return respuesta_previa

    viaje_id_str = str(datos.viaje_id)
    try:
        if viajes_m6_client.habilitada:
            viajes_m6_client.obtener_viaje(viaje_id_str)
        if datos.reserva_id is not None and reservas_m9_client.habilitada:
            reservas_m9_client.obtener_reserva(str(datos.reserva_id))
    except Exception:
        db.rollback()
        raise

    tarifa_final = db.scalar(
        select(TarifaFinal).where(TarifaFinal.viaje_id == viaje_id_str)
    )
    if tarifa_final is None:
        db.rollback()
        raise ProblemaDominioError(
            status=422,
            title="El viaje no tiene tarifa final registrada",
            detail=f"No existe tarifa final para el viaje '{viaje_id_str}'.",
            tipo="/errores/tarifa-final-requerida",
        )

    total_tarifa = _redondear(Decimal(str(tarifa_final.desglose["total"])))
    monto_solicitado = _redondear(Decimal(str(datos.monto)))
    if monto_solicitado != total_tarifa:
        db.rollback()
        raise ProblemaDominioError(
            status=422,
            title="El monto no coincide con la tarifa final",
            detail=(
                f"El monto informado ({float(monto_solicitado)}) no coincide con "
                f"la tarifa final del viaje ({float(total_tarifa)})."
            ),
            tipo="/errores/monto-invalido",
        )

    pago_existente = db.scalar(
        select(PagoContrato)
        .where(
            PagoContrato.concepto == "viaje",
            PagoContrato.viaje_id == viaje_id_str,
            PagoContrato.estado != "rechazado",
        )
        .with_for_update()
    )
    if pago_existente is not None:
        db.rollback()
        raise ProblemaDominioError(
            status=409,
            title="El viaje ya posee un pago activo",
            detail=f"El viaje '{viaje_id_str}' ya tiene un pago registrado en estado '{pago_existente.estado}'.",
            tipo="/errores/pago-existente",
        )

    metodo_resuelto = (
        datos.metodo
        if datos.metodo is not None
        else resolver_metodo_pago_viaje(str(datos.cliente_id), db)
    )

    # El id se genera antes de llamar a la pasarela para enviarlo como
    # `external_reference`: así el webhook encuentra el pago aunque haya un corte.
    pago_id = str(uuid.uuid4())
    resultado_pasarela: Dict[str, Any] = {}
    if metodo_resuelto != "efectivo":
        token = _token_para_pasarela(str(datos.cliente_id), metodo_resuelto, db)
        try:
            resultado_pasarela = pasarela_client.autorizar(
                viaje_id=viaje_id_str,
                cliente_id=str(datos.cliente_id),
                monto=float(monto_solicitado),
                idempotency_key=idempotency_key,
                token_pasarela=token,
                external_reference=pago_id,
            ) or {}
        except Exception:
            db.rollback()
            raise

    ahora = datetime.now()
    actor = str(usuario.get("sub") or "sistema")
    aprobado_por_mp = (
        resultado_pasarela.get("modo") == "mercadopago"
        and resultado_pasarela.get("estado") == "aprobado"
    )
    estado_inicial = (
        "aprobado" if metodo_resuelto == "efectivo" or aprobado_por_mp else "pendiente"
    )

    pago = PagoContrato(
        id=pago_id,
        concepto="viaje",
        viaje_id=viaje_id_str,
        reserva_id=str(datos.reserva_id) if datos.reserva_id else None,
        cliente_id=str(datos.cliente_id),
        beneficiario_id=str(datos.beneficiario_id),
        monto=monto_solicitado,
        monto_reembolsado=Decimal("0.00"),
        moneda="ARS",
        metodo=metodo_resuelto,
        estado=estado_inicial,
        referencia_externa=resultado_pasarela.get("referencia_externa"),
        creado_en=ahora,
        actualizado_en=ahora,
    )
    db.add(pago)
    db.flush()

    db.add(
        MovimientoPago(
            id=str(uuid.uuid4()),
            pago_id=pago.id,
            tipo="registro",
            monto=monto_solicitado,
            fecha=ahora,
            actor=actor,
            detalle=f"Pago de viaje registrado ({metodo_resuelto})",
        )
    )
    if estado_inicial == "aprobado":
        db.add(
            MovimientoPago(
                id=str(uuid.uuid4()),
                pago_id=pago.id,
                tipo="aprobacion",
                monto=monto_solicitado,
                fecha=ahora,
                actor="pasarela" if aprobado_por_mp else actor,
                detalle=(
                    f"Cobro aprobado por Mercado Pago ({pago.referencia_externa})"
                    if aprobado_por_mp
                    else "Cobro en efectivo aprobado en el acto"
                ),
            )
        )

    pago_dict = pago.to_dict()
    completar_idempotencia(
        db=db,
        modelo_idempotencia=ClaveIdempotencia,
        clave=idempotency_key,
        status_code=201,
        respuesta=pago_dict,
    )
    db.commit()
    db.refresh(pago)

    if estado_inicial == "aprobado":
        corr_id = obtener_contexto_correlacion().get("correlation_id")
        publicar_evento(
            event_type="pago.aprobado",
            data={
                "pago_id": pago.id,
                "viaje_id": pago.viaje_id,
                "cliente_id": pago.cliente_id,
                "monto": float(pago.monto),
                "metodo": pago.metodo,
            },
            correlation_id=corr_id,
            idempotency_key=idempotency_key,
        )
        publicar_evento_m8(
            tipo="PAGO_CAPTURADO",
            pago_id=pago.id,
            viaje_id=pago.viaje_id,
            reserva_id=pago.reserva_id,
            destinatarios=[{"usuarioId": pago.cliente_id, "rol": "CLIENTE"}],
            monto=float(pago.monto),
            moneda=pago.moneda,
            idempotency_key=idempotency_key,
            correlation_id=corr_id,
        )

    return pago.to_dict()


def listar_pagos_v1(
    db: Session,
    paginacion: PaginacionParams,
    usuario: Dict[str, Any],
    viaje_id: Optional[str] = None,
    cliente_id: Optional[str] = None,
    beneficiario_id: Optional[str] = None,
    estado: Optional[str] = None,
) -> Dict[str, Any]:
    """Lista pagos paginados aplicando filtro de propiedad para CLIENTE."""
    filtros = []
    if es_rol_restringido(usuario, "CLIENTE"):
        sub = str(usuario.get("sub") or "")
        if cliente_id is not None and cliente_id != sub:
            verificar_dueno_recurso(usuario, cliente_id, "CLIENTE")
        filtros.append(PagoContrato.cliente_id == sub)
    elif cliente_id is not None:
        filtros.append(PagoContrato.cliente_id == cliente_id)

    if viaje_id is not None:
        filtros.append(PagoContrato.viaje_id == viaje_id)
    if beneficiario_id is not None:
        filtros.append(PagoContrato.beneficiario_id == beneficiario_id)
    if estado is not None:
        filtros.append(PagoContrato.estado == estado)

    total = int(
        db.scalar(select(func.count()).select_from(PagoContrato).where(*filtros)) or 0
    )
    items = db.scalars(
        select(PagoContrato)
        .where(*filtros)
        .order_by(PagoContrato.creado_en.desc(), PagoContrato.id.asc())
        .offset(paginacion.offset)
        .limit(paginacion.size)
    ).all()

    return construir_pagina(
        items=[p.to_dict() for p in items],
        total_elementos=total,
        page=paginacion.page,
        size=paginacion.size,
    )


def obtener_pago_v1(
    pago_id: str, usuario: Dict[str, Any], db: Session
) -> Dict[str, Any]:
    """Consulta un pago por ID verificando propiedad para CLIENTE."""
    pago = db.scalar(select(PagoContrato).where(PagoContrato.id == pago_id))
    if pago is None:
        raise StarletteHTTPException(status_code=404, detail="Pago no encontrado.")
    registrar_entidades_correlacion(viaje_id=pago.viaje_id, reserva_id=pago.reserva_id)
    verificar_dueno_recurso(usuario, pago.cliente_id, "CLIENTE")
    return pago.to_dict()


def listar_movimientos_v1(
    pago_id: str,
    paginacion: PaginacionParams,
    usuario: Dict[str, Any],
    db: Session,
) -> Dict[str, Any]:
    """Lista los movimientos auditables de un pago."""
    pago = db.scalar(select(PagoContrato).where(PagoContrato.id == pago_id))
    if pago is None:
        raise StarletteHTTPException(status_code=404, detail="Pago no encontrado.")
    verificar_dueno_recurso(usuario, pago.cliente_id, "CLIENTE")

    total = int(
        db.scalar(
            select(func.count())
            .select_from(MovimientoPago)
            .where(MovimientoPago.pago_id == pago_id)
        )
        or 0
    )
    movs = db.scalars(
        select(MovimientoPago)
        .where(MovimientoPago.pago_id == pago_id)
        .order_by(MovimientoPago.fecha.asc(), MovimientoPago.id.asc())
        .offset(paginacion.offset)
        .limit(paginacion.size)
    ).all()

    return construir_pagina(
        items=[m.to_dict() for m in movs],
        total_elementos=total,
        page=paginacion.page,
        size=paginacion.size,
    )


def procesar_webhook_pasarela_v1(
    datos: AvisoPasarelaV1, db: Session
) -> Dict[str, Any]:
    """Procesa el aviso asíncrono de la pasarela con bloqueo FOR UPDATE."""
    pago_id_str = str(datos.pago_id)
    pago = db.scalar(
        select(PagoContrato)
        .where(PagoContrato.id == pago_id_str)
        .with_for_update()
    )
    if pago is None:
        raise StarletteHTTPException(status_code=404, detail="Pago no encontrado.")
    registrar_entidades_correlacion(viaje_id=pago.viaje_id, reserva_id=pago.reserva_id)

    if pago.estado != "pendiente":
        return pago.to_dict()

    ahora = datetime.now()
    pago.estado = datos.estado
    pago.referencia_externa = datos.referencia_externa
    pago.actualizado_en = ahora

    tipo_mov = "aprobacion" if datos.estado == "aprobado" else "rechazo"
    db.add(
        MovimientoPago(
            id=str(uuid.uuid4()),
            pago_id=pago.id,
            tipo=tipo_mov,
            monto=pago.monto,
            fecha=ahora,
            actor="pasarela",
            detalle=f"Aviso de pasarela ({datos.referencia_externa})",
        )
    )
    db.commit()
    db.refresh(pago)

    evento = "pago.aprobado" if datos.estado == "aprobado" else "pago.fallido"
    corr_id = obtener_contexto_correlacion().get("correlation_id")
    idemp_webhook = f"webhook-{pago.id}-{datos.referencia_externa}"
    publicar_evento(
        event_type=evento,
        data={
            "pago_id": pago.id,
            "viaje_id": pago.viaje_id,
            "reserva_id": pago.reserva_id,
            "cliente_id": pago.cliente_id,
            "monto": float(pago.monto),
            "estado": pago.estado,
            "referencia_externa": pago.referencia_externa,
        },
        correlation_id=corr_id,
        idempotency_key=idemp_webhook,
    )
    if datos.estado == "aprobado":
        publicar_evento_m8(
            tipo="PAGO_CAPTURADO",
            pago_id=pago.id,
            viaje_id=pago.viaje_id,
            reserva_id=pago.reserva_id,
            destinatarios=[{"usuarioId": pago.cliente_id, "rol": "CLIENTE"}],
            monto=float(pago.monto),
            moneda=pago.moneda,
            idempotency_key=idemp_webhook,
            correlation_id=corr_id,
        )
    else:
        publicar_evento_m8(
            tipo="PAGO_FALLIDO",
            pago_id=pago.id,
            viaje_id=pago.viaje_id,
            reserva_id=pago.reserva_id,
            destinatarios=[{"usuarioId": pago.cliente_id, "rol": "CLIENTE"}],
            monto=float(pago.monto),
            moneda=pago.moneda,
            motivo="Pago rechazado por la pasarela",
            idempotency_key=idemp_webhook,
            correlation_id=corr_id,
        )

    return pago.to_dict()


@medir_operacion_pago("cargo_cancelacion_v1")
def registrar_cargo_cancelacion_v1(
    datos: CargoCancelacionNuevoV1,
    idempotency_key: str,
    usuario: Dict[str, Any],
    db: Session,
) -> Union[Dict[str, Any], JSONResponse]:
    """Registra un cargo fijo por cancelación (sin efectivo, queda pendiente de pasarela)."""
    registrar_entidades_correlacion(
        viaje_id=str(datos.viaje_id) if datos.viaje_id else None,
        reserva_id=str(datos.reserva_id) if datos.reserva_id else None,
    )
    request_hash = calcular_hash_cuerpo(datos)
    respuesta_previa = reservar_idempotencia(
        db=db,
        modelo_idempotencia=ClaveIdempotencia,
        clave=idempotency_key,
        endpoint="POST /api/v1/cargos-cancelacion",
        request_hash=request_hash,
    )
    if respuesta_previa is not None:
        return respuesta_previa

    try:
        if datos.viaje_id is not None and viajes_m6_client.habilitada:
            viajes_m6_client.obtener_viaje(str(datos.viaje_id))
        if datos.reserva_id is not None and reservas_m9_client.habilitada:
            reservas_m9_client.obtener_reserva(str(datos.reserva_id))
        regla = obtener_regla_activa_dict(datos.tipo_vehiculo, db)
    except Exception:
        db.rollback()
        raise

    cargo = _redondear(Decimal(str(regla["cargo_cancelacion"])))
    if cargo <= Decimal("0.00"):
        db.rollback()
        raise ProblemaDominioError(
            status=422,
            title="La regla activa no define un cargo de cancelación mayor a cero",
            detail=f"El cargo de cancelación para '{datos.tipo_vehiculo}' es 0.",
            tipo="/errores/cargo-cancelacion-invalido",
        )

    condiciones_id = []
    if datos.viaje_id is not None:
        condiciones_id.append(PagoContrato.viaje_id == str(datos.viaje_id))
    if datos.reserva_id is not None:
        condiciones_id.append(PagoContrato.reserva_id == str(datos.reserva_id))

    cargo_existente = db.scalar(
        select(PagoContrato)
        .where(
            PagoContrato.concepto == "cargo_cancelacion",
            PagoContrato.estado != "rechazado",
            or_(*condiciones_id),
        )
        .with_for_update()
    )
    if cargo_existente is not None:
        db.rollback()
        raise ProblemaDominioError(
            status=409,
            title="Ya existe un cargo de cancelación activo",
            detail="Ya se registró un cargo de cancelación no rechazado para este viaje/reserva.",
            tipo="/errores/cargo-existente",
        )

    metodo_resuelto = (
        datos.metodo
        if datos.metodo is not None
        else resolver_metodo_cargo_cancelacion(str(datos.cliente_id), db)
    )

    pago_id = str(uuid.uuid4())
    resultado_pasarela: Dict[str, Any] = {}
    if metodo_resuelto is not None:
        token = _token_para_pasarela(str(datos.cliente_id), metodo_resuelto, db)
        try:
            resultado_pasarela = pasarela_client.autorizar(
                viaje_id=str(datos.viaje_id or datos.reserva_id),
                cliente_id=str(datos.cliente_id),
                monto=float(cargo),
                idempotency_key=idempotency_key,
                token_pasarela=token,
                external_reference=pago_id,
                descripcion=f"Cargo por cancelación M7 {pago_id}",
            ) or {}
        except Exception:
            db.rollback()
            raise

    ahora = datetime.now()
    actor = str(usuario.get("sub") or "sistema")
    pago = PagoContrato(
        id=pago_id,
        concepto="cargo_cancelacion",
        viaje_id=str(datos.viaje_id) if datos.viaje_id else None,
        reserva_id=str(datos.reserva_id) if datos.reserva_id else None,
        cliente_id=str(datos.cliente_id),
        beneficiario_id=None,
        monto=cargo,
        monto_reembolsado=Decimal("0.00"),
        moneda="ARS",
        metodo=metodo_resuelto,
        estado="pendiente",
        referencia_externa=resultado_pasarela.get("referencia_externa"),
        creado_en=ahora,
        actualizado_en=ahora,
    )
    db.add(pago)
    db.flush()

    db.add(
        MovimientoPago(
            id=str(uuid.uuid4()),
            pago_id=pago.id,
            tipo="registro",
            monto=cargo,
            fecha=ahora,
            actor=actor,
            detalle=datos.motivo,
        )
    )

    pago_dict = pago.to_dict()
    completar_idempotencia(
        db=db,
        modelo_idempotencia=ClaveIdempotencia,
        clave=idempotency_key,
        status_code=201,
        respuesta=pago_dict,
    )
    db.commit()
    db.refresh(pago)

    publicar_evento(
        event_type="cargo_cancelacion.registrado",
        data={
            "pago_id": pago.id,
            "viaje_id": pago.viaje_id,
            "reserva_id": pago.reserva_id,
            "cliente_id": pago.cliente_id,
            "monto": float(pago.monto),
            "motivo": datos.motivo,
        },
        correlation_id=obtener_contexto_correlacion().get("correlation_id"),
        idempotency_key=idempotency_key,
    )

    return pago.to_dict()


@medir_operacion_pago("reembolso_v1")
def reembolsar_pago_v1(
    pago_id: str,
    datos: ReembolsoNuevoV1,
    idempotency_key: str,
    usuario: Dict[str, Any],
    db: Session,
) -> Union[Dict[str, Any], JSONResponse]:
    """Registra un reembolso total o parcial validando saldo acumulado con FOR UPDATE."""
    request_hash = calcular_hash_cuerpo({"pago_id": pago_id, **datos.model_dump(mode="json")})
    respuesta_previa = reservar_idempotencia(
        db=db,
        modelo_idempotencia=ClaveIdempotencia,
        clave=idempotency_key,
        endpoint=f"POST /api/v1/pagos/{pago_id}/reembolsos",
        request_hash=request_hash,
    )
    if respuesta_previa is not None:
        return respuesta_previa

    pago = db.scalar(
        select(PagoContrato)
        .where(PagoContrato.id == pago_id)
        .with_for_update()
    )
    if pago is None:
        db.rollback()
        raise StarletteHTTPException(status_code=404, detail="Pago no encontrado.")
    registrar_entidades_correlacion(viaje_id=pago.viaje_id, reserva_id=pago.reserva_id)

    if pago.estado not in ("aprobado", "reembolsado_parcial"):
        db.rollback()
        raise ProblemaDominioError(
            status=409,
            title="El estado del pago no admite reembolsos",
            detail=f"No se puede reembolsar un pago en estado '{pago.estado}'.",
            tipo="/errores/estado-invalido",
        )

    saldo_disponible = _redondear(
        Decimal(str(pago.monto)) - Decimal(str(pago.monto_reembolsado))
    )
    monto_reembolso = (
        _redondear(Decimal(str(datos.monto)))
        if datos.monto is not None
        else saldo_disponible
    )
    if monto_reembolso <= Decimal("0.00") or monto_reembolso > saldo_disponible:
        db.rollback()
        raise ProblemaDominioError(
            status=422,
            title="Monto de reembolso inválido",
            detail=(
                f"El monto solicitado ({float(monto_reembolso)}) supera el saldo "
                f"disponible para reembolsar ({float(saldo_disponible)})."
            ),
            tipo="/errores/monto-reembolso-invalido",
        )

    nuevo_reembolsado = _redondear(
        Decimal(str(pago.monto_reembolsado)) + monto_reembolso
    )
    total_pago = _redondear(Decimal(str(pago.monto)))
    # Mercado Pago no puede devolver un cobro en efectivo: ese reintegro es manual.
    if not (pasarela_client.es_mercadopago and pago.metodo == "efectivo"):
        try:
            pasarela_client.reintegrar(
                pago_id=pago.id,
                monto=float(monto_reembolso),
                motivo=datos.motivo,
                idempotency_key=idempotency_key,
                referencia_externa=pago.referencia_externa,
                # Total ({}) solo si no hubo parciales; si no, se manda el monto restante.
                es_total=(
                    nuevo_reembolsado >= total_pago
                    and Decimal(str(pago.monto_reembolsado)) == Decimal("0")
                ),
            )
        except Exception:
            db.rollback()
            raise

    ahora = datetime.now()
    pago.monto_reembolsado = nuevo_reembolsado
    pago.estado = (
        "reembolsado"
        if nuevo_reembolsado >= _redondear(Decimal(str(pago.monto)))
        else "reembolsado_parcial"
    )
    pago.actualizado_en = ahora

    reembolso = Reembolso(
        id=str(uuid.uuid4()),
        pago_id=pago.id,
        monto=monto_reembolso,
        motivo=datos.motivo,
        creado_en=ahora,
    )
    db.add(reembolso)

    actor = str(usuario.get("sub") or "sistema")
    db.add(
        MovimientoPago(
            id=str(uuid.uuid4()),
            pago_id=pago.id,
            tipo="reembolso",
            monto=monto_reembolso,
            fecha=ahora,
            actor=actor,
            detalle=datos.motivo,
        )
    )

    reembolso_dict = reembolso.to_dict()
    completar_idempotencia(
        db=db,
        modelo_idempotencia=ClaveIdempotencia,
        clave=idempotency_key,
        status_code=201,
        respuesta=reembolso_dict,
    )
    db.commit()
    db.refresh(reembolso)

    corr_id = obtener_contexto_correlacion().get("correlation_id")
    publicar_evento(
        event_type="pago.reintegrado",
        data={
            "pago_id": pago.id,
            "reembolso_id": reembolso.id,
            "monto_reembolsado": float(monto_reembolso),
            "estado_pago": pago.estado,
            "motivo": datos.motivo,
        },
        correlation_id=corr_id,
        idempotency_key=idempotency_key,
    )
    publicar_evento_m8(
        tipo="REINTEGRO_REGISTRADO",
        pago_id=pago.id,
        viaje_id=pago.viaje_id,
        reserva_id=pago.reserva_id,
        destinatarios=[{"usuarioId": pago.cliente_id, "rol": "CLIENTE"}],
        monto=float(monto_reembolso),
        moneda=pago.moneda,
        motivo=datos.motivo,
        idempotency_key=idempotency_key,
        correlation_id=corr_id,
    )

    return reembolso.to_dict()


def listar_reembolsos_v1(
    pago_id: str,
    paginacion: PaginacionParams,
    usuario: Dict[str, Any],
    db: Session,
) -> Dict[str, Any]:
    """Lista los reembolsos de un pago verificando propiedad para CLIENTE."""
    pago = db.scalar(select(PagoContrato).where(PagoContrato.id == pago_id))
    if pago is None:
        raise StarletteHTTPException(status_code=404, detail="Pago no encontrado.")
    verificar_dueno_recurso(usuario, pago.cliente_id, "CLIENTE")

    total = int(
        db.scalar(
            select(func.count())
            .select_from(Reembolso)
            .where(Reembolso.pago_id == pago_id)
        )
        or 0
    )
    items = db.scalars(
        select(Reembolso)
        .where(Reembolso.pago_id == pago_id)
        .order_by(Reembolso.creado_en.asc(), Reembolso.id.asc())
        .offset(paginacion.offset)
        .limit(paginacion.size)
    ).all()

    return construir_pagina(
        items=[r.to_dict() for r in items],
        total_elementos=total,
        page=paginacion.page,
        size=paginacion.size,
    )


# ---------------------------------------------------------------------------
# Webhook nativo de Mercado Pago (fuera del contrato oficial)
# ---------------------------------------------------------------------------


def _partes_firma_mercadopago(x_signature: str) -> Dict[str, str]:
    """Separa `ts=<timestamp>,v1=<hex>` en un diccionario."""
    partes: Dict[str, str] = {}
    for fragmento in (x_signature or "").split(","):
        clave, _, valor = fragmento.partition("=")
        if clave.strip() and valor.strip():
            partes[clave.strip().lower()] = valor.strip()
    return partes


def construir_manifest_mercadopago(
    data_id: Optional[str], x_request_id: Optional[str], ts: Optional[str]
) -> str:
    """
    Manifest que firma Mercado Pago: `id:<data.id>;request-id:<x-request-id>;ts:<ts>;`.
    Las partes ausentes se omiten y un `data.id` alfanumérico va en minúsculas.
    """
    manifest = ""
    if data_id:
        manifest += f"id:{data_id.lower() if data_id.isalnum() else data_id};"
    if x_request_id:
        manifest += f"request-id:{x_request_id};"
    if ts:
        manifest += f"ts:{ts};"
    return manifest


def firma_mercadopago_valida(
    x_signature: Optional[str],
    x_request_id: Optional[str],
    data_id: Optional[str],
    secreto: str,
) -> bool:
    """Verifica la firma HMAC-SHA256 de una notificación de Mercado Pago."""
    partes = _partes_firma_mercadopago(x_signature or "")
    ts, v1 = partes.get("ts"), partes.get("v1")
    if not ts or not v1 or not secreto:
        return False
    esperado = hmac.new(
        secreto.encode("utf-8"),
        construir_manifest_mercadopago(data_id, x_request_id, ts).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(esperado, v1.lower())


def procesar_webhook_mercadopago_v1(
    tipo: Optional[str], mp_payment_id: Optional[str], db: Session
) -> Dict[str, Any]:
    """
    Procesa una notificación de Mercado Pago consultando el estado real del pago
    (nunca confía en el cuerpo de la notificación) y reutiliza el flujo oficial
    `procesar_webhook_pasarela_v1` (FOR UPDATE, idempotencia, movimientos y eventos).
    """
    if (tipo or "").strip().lower() != "payment" or not mp_payment_id:
        return {"procesado": False, "motivo": "notificacion-ignorada"}
    if not pasarela_client.es_mercadopago:
        return {"procesado": False, "motivo": "mercadopago-no-configurado"}

    pago_mp = pasarela_client.consultar_pago(str(mp_payment_id))
    estado_m7 = traducir_estado_mercadopago(pago_mp.get("status"))
    referencia = str(pago_mp.get("id") or mp_payment_id)
    external_reference = pago_mp.get("external_reference")

    condiciones = [PagoContrato.referencia_externa == referencia]
    if external_reference:
        condiciones.append(PagoContrato.id == str(external_reference))
    pago = db.scalar(select(PagoContrato).where(or_(*condiciones)))
    if pago is None:
        raise StarletteHTTPException(status_code=404, detail="Pago no encontrado.")

    if estado_m7 == "pendiente":
        return {"procesado": False, "estado": "pendiente", "pago_id": pago.id}

    resultado = procesar_webhook_pasarela_v1(
        AvisoPasarelaV1(pago_id=pago.id, estado=estado_m7, referencia_externa=referencia),
        db,
    )
    return {"procesado": True, "estado": resultado["estado"], "pago_id": resultado["id"]}
