from datetime import datetime
from typing import Any, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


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


# ==============================================================================
# Esquemas del contrato oficial /api/v1/tarifas/... (Etapa 2)
# ==============================================================================

def _normalizar_tipo_vehiculo(valor: str) -> Literal["auto", "moto"]:
    normalizado = str(valor).strip().lower()
    if normalizado not in ("auto", "moto"):
        raise ValueError("tipo_vehiculo debe ser 'auto' o 'moto'")
    return normalizado  # type: ignore[return-value]


class DesgloseV1(BaseModel):
    """Desglose de cálculo de tarifa según el contrato oficial."""

    tarifa_base: float = Field(..., ge=0, examples=[500.0])
    cargo_distancia: float = Field(..., ge=0, examples=[1230.0])
    cargo_tiempo: float = Field(..., ge=0, examples=[900.0])
    multiplicador_demanda: float = Field(..., ge=1.0, examples=[1.0])
    total: float = Field(..., ge=0, examples=[2630.0])


class EstimacionNuevaV1(BaseModel):
    """Solicitud de estimación de tarifa según el contrato oficial."""

    model_config = ConfigDict(extra="forbid")

    tipo_vehiculo: Literal["auto", "moto"] = Field(..., examples=["auto"])
    distancia_km: Optional[float] = Field(default=None, gt=0, examples=[8.2])
    duracion_estimada_min: Optional[float] = Field(default=None, gt=0, examples=[18.0])
    origen_lat: Optional[float] = Field(
        default=None,
        ge=-90.0,
        le=90.0,
        description="Latitud de origen opcional para consultar ruta en M4.",
        examples=[-27.4514],
    )
    origen_lng: Optional[float] = Field(
        default=None,
        ge=-180.0,
        le=180.0,
        description="Longitud de origen opcional para consultar ruta en M4.",
        examples=[-58.9867],
    )
    destino_lat: Optional[float] = Field(
        default=None,
        ge=-90.0,
        le=90.0,
        description="Latitud de destino opcional para consultar ruta en M4.",
        examples=[-27.4692],
    )
    destino_lng: Optional[float] = Field(
        default=None,
        ge=-180.0,
        le=180.0,
        description="Longitud de destino opcional para consultar ruta en M4.",
        examples=[-58.9912],
    )
    fecha_hora: Optional[datetime] = Field(
        default=None,
        description="Fecha y hora del viaje (reservas RF-9.1). Por ahora no altera el precio.",
    )
    multiplicador_demanda: float = Field(default=1.0, ge=1.0, examples=[1.0])

    @field_validator("tipo_vehiculo", mode="before")
    @classmethod
    def normalizar_vehiculo(cls, v: Any) -> str:
        return _normalizar_tipo_vehiculo(v) if isinstance(v, str) else v

    @model_validator(mode="after")
    def validar_distancia_o_coordenadas(self) -> "EstimacionNuevaV1":
        tiene_metricas = (
            self.distancia_km is not None and self.duracion_estimada_min is not None
        )
        coords = (
            self.origen_lat,
            self.origen_lng,
            self.destino_lat,
            self.destino_lng,
        )
        tiene_coords = all(c is not None for c in coords)
        if not tiene_metricas and not tiene_coords:
            raise ValueError(
                "Debe enviar 'distancia_km' y 'duracion_estimada_min', o bien las cuatro coordenadas de origen y destino."
            )
        return self


class EstimacionV1(BaseModel):
    """Respuesta de estimación de tarifa según el contrato oficial."""

    regla_id: str = Field(..., examples=["550e8400-e29b-41d4-a716-446655440000"])
    moneda: Literal["ARS"] = Field(default="ARS", examples=["ARS"])
    desglose: DesgloseV1


class TarifaFinalNuevaV1(BaseModel):
    """Solicitud de cálculo y registro de tarifa final de un viaje."""

    model_config = ConfigDict(extra="forbid")

    tipo_vehiculo: Literal["auto", "moto"] = Field(..., examples=["auto"])
    distancia_real_km: float = Field(..., gt=0, examples=[10.5])
    duracion_real_min: float = Field(..., gt=0, examples=[22.0])
    multiplicador_demanda: float = Field(default=1.0, ge=1.0, examples=[1.0])

    @field_validator("tipo_vehiculo", mode="before")
    @classmethod
    def normalizar_vehiculo(cls, v: Any) -> str:
        return _normalizar_tipo_vehiculo(v) if isinstance(v, str) else v


class TarifaFinalV1(BaseModel):
    """Tarifa final registrada para un viaje."""

    viaje_id: str
    regla_id: str
    moneda: Literal["ARS"] = "ARS"
    desglose: DesgloseV1
    calculada_en: datetime


class ReglaTarifaNuevaV1(BaseModel):
    """Datos para crear una nueva regla de tarifa."""

    model_config = ConfigDict(extra="forbid")

    tipo_vehiculo: Literal["auto", "moto"] = Field(..., examples=["auto"])
    tarifa_base: float = Field(..., ge=0, examples=[500.0])
    precio_por_km: float = Field(..., ge=0, examples=[150.0])
    precio_por_minuto: float = Field(..., ge=0, examples=[50.0])
    tarifa_minima: float = Field(..., ge=0, examples=[800.0])
    cargo_cancelacion: float = Field(default=0.0, ge=0, examples=[400.0])
    activa: bool = Field(default=True)

    @field_validator("tipo_vehiculo", mode="before")
    @classmethod
    def normalizar_vehiculo(cls, v: Any) -> str:
        return _normalizar_tipo_vehiculo(v) if isinstance(v, str) else v


class ReglaTarifaCambiosV1(BaseModel):
    """Campos modificables en PATCH de una regla de tarifa (mínimo 1 campo)."""

    model_config = ConfigDict(extra="forbid")

    tarifa_base: Optional[float] = Field(default=None, ge=0)
    precio_por_km: Optional[float] = Field(default=None, ge=0)
    precio_por_minuto: Optional[float] = Field(default=None, ge=0)
    tarifa_minima: Optional[float] = Field(default=None, ge=0)
    cargo_cancelacion: Optional[float] = Field(default=None, ge=0)
    activa: Optional[bool] = Field(default=None)

    @model_validator(mode="after")
    def validar_al_menos_un_campo(self) -> "ReglaTarifaCambiosV1":
        if not self.model_dump(exclude_unset=True):
            raise ValueError("Debe enviar al menos un campo para actualizar la regla.")
        return self


class ReglaTarifaV1(BaseModel):
    """Representación de una regla de tarifa."""

    id: str
    tipo_vehiculo: Literal["auto", "moto"]
    tarifa_base: float
    precio_por_km: float
    precio_por_minuto: float
    tarifa_minima: float
    cargo_cancelacion: float
    activa: bool


class PaginaReglasV1(BaseModel):
    """Página de reglas de tarifa."""

    page: int
    size: int
    total_elementos: int
    total_paginas: int
    items: List[ReglaTarifaV1]
