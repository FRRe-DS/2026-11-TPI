from typing import Any, Dict, List
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.metricas import medir_estimacion
from app.core.redis import eliminar_clave, guardar_json, obtener_json
from app.models.tarifas import ParametroTarifa
from app.schemas.tarifas import EstimacionRequest


def validar_datos_estimacion(datos: EstimacionRequest) -> List[Dict[str, str]]:
    errores = []

    if datos.tipo_vehiculo.lower() not in ["auto", "moto"]:
        errores.append({
            "campo": "tipo_vehiculo",
            "error": "VEHICULO INVALIDO",
            "mensaje": f"El tipo de vehículo '{datos.tipo_vehiculo}' no es válido. Debe ser 'auto' o 'moto'.",
        })

    if datos.distancia_km < 0:
        errores.append({
            "campo": "distancia_km",
            "error": "DISTANCIA NEGATIVA",
            "mensaje": "La distancia en km no puede ser negativa.",
        })

    if datos.tiempo_min <= 0:
        errores.append({
            "campo": "tiempo_min",
            "error": "TIEMPO INVALIDO",
            "mensaje": "El tiempo en minutos debe ser mayor a 0.",
        })

    return errores


def invalidar_cache_tarifas() -> None:
    """Invalida la caché de parámetros tarifarios en Redis (RNF-11)."""
    eliminar_clave("m7:tarifas:parametros:todos")
    eliminar_clave("m7:tarifas:parametro:auto")
    eliminar_clave("m7:tarifas:parametro:moto")


def obtener_todos_los_parametros(db: Session) -> List[Dict[str, Any]]:
    """Obtiene los parámetros tarifarios aplicando patrón Cache-Aside con TTL (RNF-11)."""
    clave_cache = "m7:tarifas:parametros:todos"
    cached = obtener_json(clave_cache)
    if cached is not None:
        return cached

    parametros = db.scalars(select(ParametroTarifa)).all()
    resultado = [p.to_dict() for p in parametros]

    if resultado:
        guardar_json(clave_cache, resultado, ttl=settings.REDIS_TTL_PARAMETROS)
        for p_dict in resultado:
            tipo = p_dict.get("tipo_vehiculo")
            if tipo:
                guardar_json(
                    f"m7:tarifas:parametro:{tipo.lower()}",
                    p_dict,
                    ttl=settings.REDIS_TTL_PARAMETROS,
                )

    return resultado


@medir_estimacion
def calcular_estimacion_tarifa(datos: EstimacionRequest, db: Session) -> Dict[str, Any]:
    """Calcula estimación de tarifa consultando caché de parámetros antes de base de datos."""
    errores = validar_datos_estimacion(datos)
    if errores:
        raise HTTPException(
            status_code=400,
            detail={
                "codigo": "M7_DATOS_INVALIDOS",
                "errores": errores,
            },
        )

    tipo = datos.tipo_vehiculo.lower()
    clave_param = f"m7:tarifas:parametro:{tipo}"
    cached_param = obtener_json(clave_param)

    if cached_param is not None:
        base = float(cached_param["base"])
        por_km = float(cached_param["por_km"])
        por_min = float(cached_param["por_min"])
        minima = float(cached_param["minima"])
    else:
        param = db.scalar(
            select(ParametroTarifa).where(ParametroTarifa.tipo_vehiculo == tipo)
        )
        if not param:
            raise HTTPException(status_code=404, detail="M7_SIN_PARAMETROS")

        param_dict = param.to_dict()
        guardar_json(clave_param, param_dict, ttl=settings.REDIS_TTL_PARAMETROS)
        base = float(param.base)
        por_km = float(param.por_km)
        por_min = float(param.por_min)
        minima = float(param.minima)

    costo_distancia = round(por_km * datos.distancia_km, 2)
    costo_tiempo = round(por_min * datos.tiempo_min, 2)
    subtotal = base + costo_distancia + costo_tiempo
    total = round(max(subtotal, minima), 2)

    return {
        "tipo_vehiculo": tipo,
        "base": base,
        "distancia": costo_distancia,
        "tiempo": costo_tiempo,
        "minima": minima,
        "minima_aplicada": subtotal < minima,
        "total": total,
        "moneda": "ARS",
    }
