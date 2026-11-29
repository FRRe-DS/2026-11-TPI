from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class LiquidacionRequest(BaseModel):
    """Solicitud de creación de una liquidación de haberes para un conductor (RF-7.8)."""

    conductor_id: str = Field(
        ...,
        description="Identificador único del conductor beneficiario (M3).",
        examples=["770e8400-e29b-41d4-a716-446655440111"],
    )
    desde: str = Field(
        ...,
        description="Inicio del período liquidado en formato ISO 8601 (`YYYY-MM-DD HH:MM:SS` o ISO completo).",
        examples=["2026-11-01 00:00:00"],
    )
    hasta: str = Field(
        ...,
        description="Fin del período liquidado en formato ISO 8601 (`YYYY-MM-DD HH:MM:SS` o ISO completo).",
        examples=["2026-11-15 23:59:59"],
    )
    cantidad_viajes: int = Field(
        ..., description="Cantidad total de viajes incluidos en la liquidación.", examples=[5]
    )
    bruto: float = Field(..., description="Monto bruto total del período (ARS).", examples=[15000.0])
    comision: float = Field(
        ..., description="Comisión total retenida por la plataforma (ARS).", examples=[2250.0]
    )
    neto: float = Field(
        ..., description="Importe neto a transferir al conductor (ARS).", examples=[12750.0]
    )
    idempotency_key: str = Field(
        ...,
        description="Clave única de idempotencia para evitar liquidaciones duplicadas.",
        examples=["liq-550e8400-e29b-41d4-a716-446655440000"],
    )


class LiquidacionResponse(BaseModel):
    """Liquidación de haberes registrada para un conductor."""

    id: str = Field(..., description="Identificador único (UUID) de la liquidación.")
    conductor_id: str = Field(..., description="Identificador del conductor.")
    desde: datetime = Field(..., description="Fecha y hora de inicio del período.")
    hasta: datetime = Field(..., description="Fecha y hora de fin del período.")
    cantidad_viajes: int = Field(..., examples=[5])
    bruto: float = Field(..., examples=[15000.0])
    comision: float = Field(..., examples=[2250.0])
    neto: float = Field(..., examples=[12750.0])
    estado: str = Field(..., description="Estado actual de la liquidación (`pendiente`, `pagada`, etc.).", examples=["pendiente"])
    idempotency_key: str = Field(..., description="Clave de idempotencia registrada.")
    creado_en: Optional[datetime] = Field(default=None)
    actualizado_en: Optional[datetime] = Field(default=None)


class CrearLiquidacionResponse(BaseModel):
    """Respuesta al crear (o recuperar idempotentemente) una liquidación."""

    mensaje: str = Field(..., examples=["Liquidación creada"])
    liquidacion: LiquidacionResponse
    idempotency_key: str
