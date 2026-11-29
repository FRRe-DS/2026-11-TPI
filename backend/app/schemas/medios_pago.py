from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field


class MedioPagoRequest(BaseModel):
    """Datos para registrar un medio de pago de un cliente (RF-7.2)."""

    cliente_id: str = Field(
        ...,
        description="Identificador del cliente propietario del medio de pago (M2).",
        examples=["550e8400-e29b-41d4-a716-446655440000"],
    )
    tipo: str = Field(
        ...,
        description="Tipo de medio de pago permitido: `tarjeta`, `billetera` o `efectivo`.",
        examples=["tarjeta"],
    )
    alias: str = Field(
        ...,
        description="Nombre descriptivo elegido por el cliente (1 a 40 caracteres).",
        examples=["Visa Platinum"],
    )
    ultimos4: Optional[str] = Field(
        default=None,
        description="Últimos 4 dígitos numéricos (solo si aplica a tarjeta).",
        examples=["4242"],
    )
    predeterminado: bool = Field(
        default=False,
        description="Marca el medio de pago como predeterminado para el cliente.",
        examples=[True],
    )


class MedioPagoCreateResponse(BaseModel):
    """Representación de un medio de pago recién registrado."""

    id: str = Field(..., description="Identificador único (UUID) del medio de pago.")
    cliente_id: str = Field(..., description="Identificador del cliente.")
    tipo: Literal["tarjeta", "billetera", "efectivo"] = Field(..., examples=["tarjeta"])
    alias: str = Field(..., examples=["Visa Platinum"])
    ultimos4: Optional[str] = Field(default=None, examples=["4242"])
    predeterminado: bool = Field(..., examples=[True])


class MedioPagoResponse(MedioPagoCreateResponse):
    """Representación completa de un medio de pago almacenado."""

    creado_en: Optional[datetime] = Field(
        default=None, description="Fecha y hora de creación del medio de pago."
    )
