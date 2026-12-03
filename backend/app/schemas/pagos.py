from datetime import datetime
import uuid
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

EstadoPago = Literal[
    "autorizado",
    "rechazado",
    "capturado",
    "cancelado_con_cargo",
    "reintegrado_parcial",
    "reintegrado",
]


class PagoAutorizarRequest(BaseModel):
    """Solicitud de autorización de pago para un viaje (RF-7.3, RF-7.6)."""

    viaje_id: str = Field(..., description="Identificador único del viaje (M6).", examples=["viaje-1001"])
    cliente_id: str = Field(
        ...,
        description="Identificador del cliente que abona el viaje (M2).",
        examples=["550e8400-e29b-41d4-a716-446655440000"],
    )
    conductor_id: Optional[str] = Field(
        default=None,
        description="Identificador del conductor asignado al viaje (M3).",
        examples=["770e8400-e29b-41d4-a716-446655440111"],
    )
    medio_pago_id: Optional[str] = Field(
        default=None,
        description="Identificador del medio de pago previamente registrado.",
        examples=["990e8400-e29b-41d4-a716-446655440222"],
    )
    tipo_vehiculo: Literal["auto", "moto"] = Field(
        ..., description="Tipo de vehículo del viaje.", examples=["auto"]
    )
    monto_estimado: float = Field(
        ..., description="Importe estimado a autorizar (ARS).", examples=[3000.0]
    )
    comision_pct: Optional[float] = Field(
        default=None, description="Porcentaje de comisión aplicable al viaje.", examples=[15.0]
    )
    idempotency_key: str = Field(
        ...,
        description="Clave única de idempotencia para evitar autorizaciones duplicadas.",
        examples=["auth-550e8400-e29b-41d4-a716-446655440000"],
    )


class PagoCapturarRequest(BaseModel):
    """Solicitud de captura de un pago previamente autorizado (RF-7.3, RF-7.6)."""

    pago_id: str = Field(..., description="Identificador único del pago a capturar.")
    monto_final: Optional[float] = Field(
        default=None,
        description="Importe final confirmado del viaje (si se omite, se captura el `monto_estimado`).",
        examples=[3200.0],
    )
    idempotency_key: str = Field(
        ...,
        description="Clave única de idempotencia para la operación de captura.",
        examples=["cap-550e8400-e29b-41d4-a716-446655440000"],
    )


class CargoCancelacionRequest(BaseModel):
    """Solicitud de registro de cargo por cancelación (RF-7.4, RF-7.6)."""

    pago_id: str = Field(..., description="Identificador único del pago asociado al viaje cancelado.")
    motivo: str = Field(
        default="Cancelación solicitada por el cliente",
        description="Motivo de la cancelación con cargo.",
        examples=["Cliente canceló luego de asignación"],
    )
    idempotency_key: str = Field(
        ...,
        description="Clave única de idempotencia para evitar cargos duplicados.",
        examples=["canc-550e8400-e29b-41d4-a716-446655440000"],
    )


class ReintegroRequest(BaseModel):
    """Solicitud de reintegro total o parcial de un pago (RF-7.5, RF-7.6)."""

    pago_id: str = Field(..., description="Identificador único del pago a reintegrar.")
    monto: float = Field(..., description="Importe a reintegrar (ARS).", examples=[500.0])
    motivo: str = Field(
        default="Reintegro por ajuste posterior",
        description="Justificación del reintegro.",
        examples=["Ajuste por error de tarifa"],
    )
    idempotency_key: str = Field(
        ...,
        description="Clave única de idempotencia para evitar reintegros duplicados.",
        examples=["reint-550e8400-e29b-41d4-a716-446655440000"],
    )


class PagoResponse(BaseModel):
    """Estado actual y atributos financieros de un pago."""

    id: str = Field(..., description="Identificador único (UUID) del pago.")
    viaje_id: str = Field(..., description="Identificador del viaje asociado.")
    cliente_id: str = Field(..., description="Identificador del cliente.")
    conductor_id: Optional[str] = Field(default=None, description="Identificador del conductor.")
    medio_pago_id: Optional[str] = Field(default=None, description="Identificador del medio de pago.")
    tipo_vehiculo: Literal["auto", "moto"] = Field(..., examples=["auto"])
    monto_estimado: float = Field(..., examples=[3000.0])
    monto_final: Optional[float] = Field(default=None, examples=[3200.0])
    comision_pct: Optional[float] = Field(default=None, examples=[15.0])
    estado: EstadoPago = Field(..., examples=["autorizado"])
    capturado_en: Optional[datetime] = Field(default=None)
    liquidacion_id: Optional[str] = Field(default=None)
    creado_en: Optional[datetime] = Field(default=None)
    actualizado_en: Optional[datetime] = Field(default=None)


class OperacionFinancieraResponse(BaseModel):
    """Registro auditable de una operación financiera sobre un pago (RF-7.7)."""

    id: str = Field(..., description="Identificador único de la operación.")
    pago_id: str = Field(..., description="Identificador del pago afectado.")
    tipo: str = Field(
        ...,
        description="Tipo de operación (`autorizacion`, `captura`, `cargo_cancelacion`, `reintegro`).",
        examples=["captura"],
    )
    monto: float = Field(..., description="Importe de la operación (ARS).", examples=[3200.0])
    resultado: str = Field(..., description="Resultado de la operación (`ok`, `rechazado`).", examples=["ok"])
    motivo: Optional[str] = Field(default=None, description="Motivo o descripción de la operación.")
    idempotency_key: str = Field(..., description="Clave de idempotencia registrada.")
    detalle: Dict[str, Any] = Field(..., description="Metadatos estructurados de auditoría.")
    creado_en: Optional[datetime] = Field(default=None, description="Timestamp de registro.")


class PagoOperacionResponse(BaseModel):
    """Respuesta estándar de autorización o captura de pago."""

    mensaje: str = Field(..., examples=["Pago autorizado"])
    pago: PagoResponse
    idempotency_key: str


class CargoCancelacionResponse(BaseModel):
    """Respuesta al registrar un cargo por cancelación."""

    mensaje: str = Field(..., examples=["Cargo de cancelación registrado"])
    cargo: Optional[float] = Field(
        default=None,
        description="Importe del cargo aplicado (ARS). Puede omitirse en reintentos idempotentes.",
        examples=[400.0],
    )
    pago: PagoResponse
    idempotency_key: str


class ReintegroResponse(BaseModel):
    """Respuesta al registrar un reintegro total o parcial."""

    mensaje: str = Field(..., examples=["Reintegro registrado"])
    pago: PagoResponse
    monto_reintegrado: Optional[float] = Field(
        default=None,
        description="Importe reintegrado (ARS). Puede omitirse en reintentos idempotentes.",
        examples=[500.0],
    )
    idempotency_key: str


# ==============================================================================
# Esquemas del contrato oficial /api/v1/pagos y /api/v1/cargos-cancelacion (Etapa 3)
# ==============================================================================

class PagoNuevoV1(BaseModel):
    """Solicitud de registro de pago de un viaje según el contrato oficial v1.1.0."""

    model_config = ConfigDict(extra="forbid")

    viaje_id: uuid.UUID
    reserva_id: Optional[uuid.UUID] = None
    cliente_id: uuid.UUID
    beneficiario_id: uuid.UUID
    monto: float = Field(..., gt=0, examples=[3000.0])
    metodo: Optional[Literal["tarjeta", "efectivo", "billetera_virtual"]] = Field(
        default=None,
        description="Opcional. Si no llega, M7 usa el medio predeterminado del cliente o efectivo.",
    )


class PagoV1(BaseModel):
    """Representación oficial de un pago o cargo por cancelación."""

    id: str
    concepto: Literal["viaje", "cargo_cancelacion"]
    viaje_id: Optional[str] = None
    reserva_id: Optional[str] = None
    cliente_id: str
    beneficiario_id: Optional[str] = None
    monto: float
    monto_reembolsado: float
    moneda: Literal["ARS"] = "ARS"
    metodo: Optional[Literal["tarjeta", "efectivo", "billetera_virtual"]] = None
    estado: Literal[
        "pendiente",
        "aprobado",
        "rechazado",
        "reembolsado",
        "reembolsado_parcial",
    ]
    referencia_externa: Optional[str] = None
    creado_en: datetime
    actualizado_en: datetime


class PaginaPagosV1(BaseModel):
    """Página de pagos."""

    page: int
    size: int
    total_elementos: int
    total_paginas: int
    items: List[PagoV1]


class AvisoPasarelaV1(BaseModel):
    """Notificación entrante desde la pasarela de pago (webhook)."""

    model_config = ConfigDict(extra="forbid")

    referencia_externa: str = Field(..., min_length=1)
    pago_id: uuid.UUID
    estado: Literal["aprobado", "rechazado"]


class CargoCancelacionNuevoV1(BaseModel):
    """Solicitud de cargo fijo por cancelación (no acepta efectivo)."""

    model_config = ConfigDict(extra="forbid")

    viaje_id: Optional[uuid.UUID] = None
    reserva_id: Optional[uuid.UUID] = None
    cliente_id: uuid.UUID
    tipo_vehiculo: Literal["auto", "moto"]
    metodo: Optional[Literal["tarjeta", "billetera_virtual"]] = Field(
        default=None,
        description="Opcional. No se acepta efectivo; si se omite, M7 usa tarjeta o billetera del cliente.",
    )
    motivo: str = Field(..., min_length=1, max_length=500)

    @field_validator("tipo_vehiculo", mode="before")
    @classmethod
    def normalizar_vehiculo(cls, v: Any) -> Any:
        return v.strip().lower() if isinstance(v, str) else v

    @model_validator(mode="after")
    def validar_identificador_viaje_o_reserva(self) -> "CargoCancelacionNuevoV1":
        if self.viaje_id is None and self.reserva_id is None:
            raise ValueError("Debe informar al menos viaje_id o reserva_id.")
        return self


class MovimientoV1(BaseModel):
    """Movimiento auditable de un pago."""

    id: str
    pago_id: str
    tipo: Literal["registro", "aprobacion", "rechazo", "reembolso"]
    monto: float
    fecha: datetime
    actor: str
    detalle: Optional[str] = None


class PaginaMovimientosV1(BaseModel):
    """Página de movimientos de un pago."""

    page: int
    size: int
    total_elementos: int
    total_paginas: int
    items: List[MovimientoV1]


class ReembolsoNuevoV1(BaseModel):
    """Solicitud de reembolso total o parcial."""

    model_config = ConfigDict(extra="forbid")

    monto: Optional[float] = Field(default=None, gt=0)
    motivo: str = Field(..., min_length=1, max_length=500)


class ReembolsoV1(BaseModel):
    """Representación de un reembolso registrado."""

    id: str
    pago_id: str
    monto: float
    motivo: str
    creado_en: datetime


class PaginaReembolsosV1(BaseModel):
    """Página de reembolsos de un pago."""

    page: int
    size: int
    total_elementos: int
    total_paginas: int
    items: List[ReembolsoV1]
