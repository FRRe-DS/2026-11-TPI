from datetime import datetime
from typing import List, Literal, Optional
import uuid

from pydantic import BaseModel, ConfigDict, Field, model_validator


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


# ==============================================================================
# Esquemas del contrato oficial v1.1.0: /api/v1/medios-pago (RF-7.2)
# ==============================================================================

MetodoPagoV1 = Literal["tarjeta", "billetera_virtual", "efectivo"]


class MedioPagoNuevoV1(BaseModel):
    """Solicitud para registrar un medio de pago del cliente (contrato v1.1.0)."""

    model_config = ConfigDict(extra="forbid")

    cliente_id: uuid.UUID
    tipo: MetodoPagoV1
    token_pasarela: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=255,
        description="Token provisto por la pasarela (requerido para tarjeta/billetera; prohibido en efectivo).",
    )
    ultimos_4: Optional[str] = Field(
        default=None,
        pattern=r"^[0-9]{4}$",
        description="Últimos 4 dígitos de la tarjeta (solo para tipo `tarjeta`).",
    )
    alias: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=50,
        description="Nombre descriptivo elegido por el cliente.",
    )
    predeterminado: bool = Field(
        default=False,
        description="Si es `true`, pasa a ser el medio predeterminado del cliente.",
    )

    @model_validator(mode="after")
    def validar_reglas_tipo(self) -> "MedioPagoNuevoV1":
        if self.tipo == "efectivo":
            if self.token_pasarela is not None:
                raise ValueError("El medio de pago en efectivo no admite token_pasarela.")
            if self.ultimos_4 is not None:
                raise ValueError("El medio de pago en efectivo no admite ultimos_4.")
        else:
            if not self.token_pasarela:
                raise ValueError(
                    f"El tipo '{self.tipo}' requiere token_pasarela de la pasarela."
                )
            if self.tipo != "tarjeta" and self.ultimos_4 is not None:
                raise ValueError("ultimos_4 solo aplica a medios de pago de tipo 'tarjeta'.")
        return self


class MedioPagoCambiosV1(BaseModel):
    """Campos modificables en PATCH /api/v1/medios-pago/{medio_pago_id}."""

    model_config = ConfigDict(extra="forbid")

    predeterminado: Optional[Literal[True]] = Field(
        default=None,
        description="Si es `true`, pasa a ser el medio predeterminado del cliente.",
    )
    alias: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=50,
        description="Nuevo alias del medio de pago.",
    )

    @model_validator(mode="after")
    def validar_al_menos_un_campo(self) -> "MedioPagoCambiosV1":
        if not self.model_dump(exclude_unset=True):
            raise ValueError("Debe informar al menos `predeterminado` o `alias`.")
        return self


class MedioPagoV1(BaseModel):
    """Representación oficial de un medio de pago (nunca expone `token_pasarela`)."""

    id: str
    cliente_id: str
    tipo: MetodoPagoV1
    ultimos_4: Optional[str] = None
    alias: Optional[str] = None
    predeterminado: bool
    creado_en: datetime


class PaginaMediosPagoV1(BaseModel):
    """Página de medios de pago vigentes."""

    page: int
    size: int
    total_elementos: int
    total_paginas: int
    items: List[MedioPagoV1]
