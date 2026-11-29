from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field


class EstimacionRequest(BaseModel):
    """Datos requeridos para calcular la estimación de tarifa de un viaje (RF-7.1)."""

    tipo_vehiculo: str = Field(
        ...,
        description="Tipo de vehículo solicitado (`auto` o `moto`).",
        examples=["auto"],
    )
    distancia_km: float = Field(
        ...,
        description="Distancia estimada del recorrido en kilómetros (>= 0).",
        examples=[10.0],
    )
    tiempo_min: float = Field(
        ...,
        description="Duración estimada del recorrido en minutos (> 0).",
        examples=[20.0],
    )


class ParametroTarifaResponse(BaseModel):
    """Parámetros vigentes de tarificación por tipo de vehículo."""

    tipo_vehiculo: Literal["auto", "moto"] = Field(
        ..., description="Categoría del vehículo.", examples=["auto"]
    )
    base: float = Field(..., description="Tarifa base de bajada de bandera (ARS).", examples=[500.0])
    por_km: float = Field(..., description="Importe por kilómetro recorrido (ARS).", examples=[150.0])
    por_min: float = Field(..., description="Importe por minuto de viaje (ARS).", examples=[50.0])
    minima: float = Field(..., description="Tarifa mínima garantizada (ARS).", examples=[800.0])
    cargo_cancelacion: float = Field(
        ..., description="Cargo fijo aplicable ante cancelación con penalidad (ARS).", examples=[400.0]
    )
    comision_pct: float = Field(
        ..., description="Porcentaje de comisión de la plataforma (%).", examples=[15.0]
    )
    actualizado_en: Optional[datetime] = Field(
        default=None, description="Fecha y hora de la última actualización de parámetros."
    )


class EstimacionResponse(BaseModel):
    """Desglose y total de la tarifa estimada para un viaje."""

    tipo_vehiculo: Literal["auto", "moto"] = Field(..., examples=["auto"])
    base: float = Field(..., description="Tarifa base aplicada (ARS).", examples=[500.0])
    distancia: float = Field(..., description="Costo calculado por distancia (ARS).", examples=[1500.0])
    tiempo: float = Field(..., description="Costo calculado por tiempo (ARS).", examples=[1000.0])
    minima: float = Field(..., description="Tarifa mínima configurada para el vehículo (ARS).", examples=[800.0])
    minima_aplicada: bool = Field(
        ..., description="Indica si se aplicó el piso de tarifa mínima.", examples=[False]
    )
    total: float = Field(..., description="Importe total estimado (ARS).", examples=[3000.0])
    moneda: Literal["ARS"] = Field(default="ARS", description="Código de moneda ISO 4217.", examples=["ARS"])
