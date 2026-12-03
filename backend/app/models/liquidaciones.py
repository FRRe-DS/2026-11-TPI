import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional

from sqlalchemy import JSON, Date, DateTime, Integer, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class Liquidacion(Base):
    __tablename__ = "liquidaciones"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    conductor_id: Mapped[str] = mapped_column(String(36), nullable=False)
    desde: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    hasta: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    cantidad_viajes: Mapped[int] = mapped_column(Integer, nullable=False)
    bruto: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    comision: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    neto: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    estado: Mapped[str] = mapped_column(String(20), nullable=False, default="pendiente")
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    creado_en: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        server_default=func.now(),
    )
    actualizado_en: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "conductor_id": self.conductor_id,
            "desde": self.desde,
            "hasta": self.hasta,
            "cantidad_viajes": self.cantidad_viajes,
            "bruto": float(self.bruto),
            "comision": float(self.comision),
            "neto": float(self.neto),
            "estado": self.estado,
            "idempotency_key": self.idempotency_key,
            "creado_en": self.creado_en,
            "actualizado_en": self.actualizado_en,
        }


class LiquidacionContrato(Base):
    __tablename__ = "liquidaciones_contrato"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    beneficiario_id: Mapped[str] = mapped_column(String(36), nullable=False)
    periodo_desde: Mapped[date] = mapped_column(Date, nullable=False)
    periodo_hasta: Mapped[date] = mapped_column(Date, nullable=False)
    pago_ids: Mapped[List[str]] = mapped_column(JSON, nullable=False, default=list)
    monto_bruto: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    comision_plataforma: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    cobrado_en_efectivo: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    monto_neto: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    moneda: Mapped[str] = mapped_column(String(3), nullable=False, default="ARS")
    estado: Mapped[str] = mapped_column(String(20), nullable=False, default="pendiente")
    referencia_transferencia: Mapped[Optional[str]] = mapped_column(
        String(100), nullable=True
    )
    creada_en: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        server_default=func.now(),
    )
    actualizada_en: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "beneficiario_id": self.beneficiario_id,
            "periodo_desde": self.periodo_desde.isoformat(),
            "periodo_hasta": self.periodo_hasta.isoformat(),
            "pago_ids": list(self.pago_ids or []),
            "monto_bruto": float(self.monto_bruto),
            "comision_plataforma": float(self.comision_plataforma),
            "cobrado_en_efectivo": float(self.cobrado_en_efectivo),
            "monto_neto": float(self.monto_neto),
            "moneda": self.moneda,
            "estado": self.estado,
            "referencia_transferencia": self.referencia_transferencia,
            "creada_en": self.creada_en,
            "actualizada_en": self.actualizada_en,
        }

