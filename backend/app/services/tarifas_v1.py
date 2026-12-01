"""
Lógica de negocio para el dominio Tarifas del contrato oficial /api/v1/tarifas/... (Etapa 2).
Reutiliza ReglaTarifa / TarifaFinal (ORM), caché Redis (RNF-11) y métricas OTel.
"""
import time
import uuid
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, Optional

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.clients.consorcio import ubicacion_m4_client, viajes_m6_client
from app.core.config import settings
from app.core.contrato_utils import PaginacionParams, construir_pagina
from app.core.errors import ProblemaDominioError
from app.core.metricas import duracion_calculo_tarifa, estimaciones_tarifa
from app.core.redis import eliminar_clave, guardar_json, obtener_json
from app.models.tarifas import ReglaTarifa, TarifaFinal
from app.schemas.tarifas import (
    EstimacionNuevaV1,
    ReglaTarifaCambiosV1,
    ReglaTarifaNuevaV1,
    TarifaFinalNuevaV1,
)

CACHE_KEY_REGLA_ACTIVA = "m7:v1:tarifas:regla_activa:{tipo}"
CACHE_KEY_RUTA_M4 = (
    "m7:v1:rutas:{tipo}:{olat:.4f}:{olng:.4f}:{dlat:.4f}:{dlng:.4f}"
)


def _redondear_centavo(valor: Decimal) -> Decimal:
    return valor.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def invalidar_cache_reglas(tipo_vehiculo: Optional[str] = None) -> None:
    """Invalida la caché Redis de reglas activas v1 (RNF-11)."""
    if tipo_vehiculo:
        eliminar_clave(CACHE_KEY_REGLA_ACTIVA.format(tipo=tipo_vehiculo.lower()))
    else:
        eliminar_clave(CACHE_KEY_REGLA_ACTIVA.format(tipo="auto"))
        eliminar_clave(CACHE_KEY_REGLA_ACTIVA.format(tipo="moto"))


def obtener_regla_activa_dict(tipo_vehiculo: str, db: Session) -> Dict[str, Any]:
    """Obtiene la regla activa para `tipo_vehiculo` usando Cache-Aside en Redis."""
    tipo = tipo_vehiculo.strip().lower()
    clave = CACHE_KEY_REGLA_ACTIVA.format(tipo=tipo)
    cached = obtener_json(clave)
    if cached is not None:
        return cached

    regla = db.scalar(
        select(ReglaTarifa).where(
            ReglaTarifa.tipo_vehiculo == tipo,
            ReglaTarifa.activa.is_(True),
        )
    )
    if regla is None:
        raise ProblemaDominioError(
            status=422,
            title="No hay una regla de tarifa activa para el tipo de vehículo",
            detail=f"No existe una regla de tarifa activa para '{tipo}'.",
            tipo="/errores/sin-regla-activa",
        )

    regla_dict = regla.to_dict()
    guardar_json(clave, regla_dict, ttl=settings.REDIS_TTL_PARAMETROS)
    return regla_dict


def _calcular_desglose(
    regla: Dict[str, Any],
    distancia_km: float,
    duracion_min: float,
    multiplicador_demanda: float,
) -> Dict[str, float]:
    base = Decimal(str(regla["tarifa_base"]))
    por_km = Decimal(str(regla["precio_por_km"]))
    por_min = Decimal(str(regla["precio_por_minuto"]))
    minima = Decimal(str(regla["tarifa_minima"]))
    mult = Decimal(str(multiplicador_demanda))

    cargo_distancia = _redondear_centavo(por_km * Decimal(str(distancia_km)))
    cargo_tiempo = _redondear_centavo(por_min * Decimal(str(duracion_min)))
    subtotal = (base + cargo_distancia + cargo_tiempo) * mult
    total = _redondear_centavo(max(subtotal, minima))

    return {
        "tarifa_base": float(_redondear_centavo(base)),
        "cargo_distancia": float(cargo_distancia),
        "cargo_tiempo": float(cargo_tiempo),
        "multiplicador_demanda": float(mult),
        "total": float(total),
    }


def estimar_tarifa_v1(datos: EstimacionNuevaV1, db: Session) -> Dict[str, Any]:
    """Calcula la estimación de tarifa sin persistirla (POST /api/v1/tarifas/estimaciones)."""
    inicio = time.perf_counter()
    atributos = {"tipo_vehiculo": datos.tipo_vehiculo, "resultado": "ok"}
    try:
        distancia_km = datos.distancia_km
        duracion_min = datos.duracion_estimada_min
        if distancia_km is None or duracion_min is None:
            olat = float(datos.origen_lat)  # type: ignore[arg-type]
            olng = float(datos.origen_lng)  # type: ignore[arg-type]
            dlat = float(datos.destino_lat)  # type: ignore[arg-type]
            dlng = float(datos.destino_lng)  # type: ignore[arg-type]
            clave_ruta = CACHE_KEY_RUTA_M4.format(
                tipo=datos.tipo_vehiculo.lower(),
                olat=olat,
                olng=olng,
                dlat=dlat,
                dlng=dlng,
            )
            ruta = obtener_json(clave_ruta)
            if ruta is None:
                if not ubicacion_m4_client.habilitada:
                    raise ProblemaDominioError(
                        status=422,
                        title="Integración con M4 Ubicación no configurada",
                        detail="Debe enviar distancia_km y duracion_estimada_min o configurar M4_UBICACION_URL.",
                        tipo="/errores/m4-no-configurado",
                    )
                ruta = ubicacion_m4_client.estimar_ruta(
                    origen_lat=olat,
                    origen_lng=olng,
                    destino_lat=dlat,
                    destino_lng=dlng,
                    tipo_vehiculo=datos.tipo_vehiculo,
                )
                guardar_json(clave_ruta, ruta, ttl=settings.REDIS_TTL_PARAMETROS)
            distancia_km = float(ruta["distancia_km"])
            duracion_min = float(ruta["duracion_min"])

        regla = obtener_regla_activa_dict(datos.tipo_vehiculo, db)
        desglose = _calcular_desglose(
            regla=regla,
            distancia_km=distancia_km,
            duracion_min=duracion_min,
            multiplicador_demanda=datos.multiplicador_demanda,
        )
        return {
            "regla_id": regla["id"],
            "moneda": "ARS",
            "desglose": desglose,
        }
    except ProblemaDominioError:
        atributos["resultado"] = "sin_regla_activa"
        raise
    except Exception:
        atributos["resultado"] = "error"
        raise
    finally:
        estimaciones_tarifa.add(1, atributos)
        duracion_calculo_tarifa.record(
            (time.perf_counter() - inicio) * 1000, atributos
        )


def calcular_tarifa_final_v1(
    viaje_id: str, datos: TarifaFinalNuevaV1, db: Session
) -> Dict[str, Any]:
    """Calcula y registra la tarifa final única de un viaje terminado."""
    existente = db.scalar(
        select(TarifaFinal).where(TarifaFinal.viaje_id == viaje_id)
    )
    if existente is not None:
        raise ProblemaDominioError(
            status=409,
            title="La tarifa final del viaje ya fue registrada",
            detail=f"El viaje '{viaje_id}' ya tiene una tarifa final calculada.",
            tipo="/errores/tarifa-final-existente",
        )

    if viajes_m6_client.habilitada:
        viajes_m6_client.obtener_viaje(viaje_id)

    regla = obtener_regla_activa_dict(datos.tipo_vehiculo, db)
    desglose = _calcular_desglose(
        regla=regla,
        distancia_km=datos.distancia_real_km,
        duracion_min=datos.duracion_real_min,
        multiplicador_demanda=datos.multiplicador_demanda,
    )

    tarifa_final = TarifaFinal(
        viaje_id=viaje_id,
        regla_id=regla["id"],
        moneda="ARS",
        desglose=desglose,
    )
    db.add(tarifa_final)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ProblemaDominioError(
            status=409,
            title="La tarifa final del viaje ya fue registrada",
            detail=f"El viaje '{viaje_id}' ya tiene una tarifa final calculada.",
            tipo="/errores/tarifa-final-existente",
        ) from exc

    db.refresh(tarifa_final)
    return tarifa_final.to_dict()


def obtener_tarifa_final_v1(viaje_id: str, db: Session) -> Dict[str, Any]:
    """Obtiene la tarifa final registrada para un viaje o responde 404."""
    tarifa_final = db.scalar(
        select(TarifaFinal).where(TarifaFinal.viaje_id == viaje_id)
    )
    if tarifa_final is None:
        raise StarletteHTTPException(
            status_code=404,
            detail="El viaje todavía no tiene tarifa final registrada.",
        )
    return tarifa_final.to_dict()


def listar_reglas_v1(
    db: Session,
    paginacion: PaginacionParams,
    tipo_vehiculo: Optional[str] = None,
    solo_activas: bool = False,
) -> Dict[str, Any]:
    """Lista las reglas de tarifa paginadas con filtros opcionales."""
    filtros = []
    if tipo_vehiculo is not None:
        filtros.append(ReglaTarifa.tipo_vehiculo == tipo_vehiculo.strip().lower())
    if solo_activas:
        filtros.append(ReglaTarifa.activa.is_(True))

    stmt_count = select(func.count()).select_from(ReglaTarifa).where(*filtros)
    total = int(db.scalar(stmt_count) or 0)

    stmt_items = (
        select(ReglaTarifa)
        .where(*filtros)
        .order_by(ReglaTarifa.creado_en.desc(), ReglaTarifa.id.asc())
        .offset(paginacion.offset)
        .limit(paginacion.size)
    )
    reglas = db.scalars(stmt_items).all()
    return construir_pagina(
        items=[r.to_dict() for r in reglas],
        total_elementos=total,
        page=paginacion.page,
        size=paginacion.size,
    )


def _desactivar_reglas_tipo(db: Session, tipo_vehiculo: str, excluir_id: Optional[str] = None) -> None:
    """Desactiva reglas activas previas del mismo tipo de vehículo."""
    stmt = (
        update(ReglaTarifa)
        .where(
            ReglaTarifa.tipo_vehiculo == tipo_vehiculo,
            ReglaTarifa.activa.is_(True),
        )
        .values(activa=False)
    )
    if excluir_id is not None:
        stmt = stmt.where(ReglaTarifa.id != excluir_id)
    db.execute(stmt)


def crear_regla_v1(datos: ReglaTarifaNuevaV1, db: Session) -> Dict[str, Any]:
    """Crea una regla de tarifa; si es activa, desactiva la anterior del mismo tipo."""
    if datos.activa:
        _desactivar_reglas_tipo(db, datos.tipo_vehiculo)

    regla = ReglaTarifa(
        id=str(uuid.uuid4()),
        tipo_vehiculo=datos.tipo_vehiculo,
        tarifa_base=datos.tarifa_base,
        precio_por_km=datos.precio_por_km,
        precio_por_minuto=datos.precio_por_minuto,
        tarifa_minima=datos.tarifa_minima,
        cargo_cancelacion=datos.cargo_cancelacion,
        activa=datos.activa,
    )
    db.add(regla)
    db.commit()
    db.refresh(regla)

    invalidar_cache_reglas(datos.tipo_vehiculo)
    return regla.to_dict()


def obtener_regla_v1(regla_id: str, db: Session) -> Dict[str, Any]:
    """Consulta una regla de tarifa por ID o responde 404."""
    regla = db.scalar(select(ReglaTarifa).where(ReglaTarifa.id == regla_id))
    if regla is None:
        raise StarletteHTTPException(
            status_code=404,
            detail="Regla de tarifa no encontrada.",
        )
    return regla.to_dict()


def actualizar_regla_v1(
    regla_id: str, datos: ReglaTarifaCambiosV1, db: Session
) -> Dict[str, Any]:
    """Actualiza parcialmente una regla de tarifa e invalida caché Redis."""
    regla = db.scalar(select(ReglaTarifa).where(ReglaTarifa.id == regla_id))
    if regla is None:
        raise StarletteHTTPException(
            status_code=404,
            detail="Regla de tarifa no encontrada.",
        )

    cambios = datos.model_dump(exclude_unset=True)
    if cambios.get("activa") is True:
        _desactivar_reglas_tipo(db, regla.tipo_vehiculo, excluir_id=regla.id)

    for campo, valor in cambios.items():
        setattr(regla, campo, valor)

    db.commit()
    db.refresh(regla)

    invalidar_cache_reglas(regla.tipo_vehiculo)
    return regla.to_dict()
