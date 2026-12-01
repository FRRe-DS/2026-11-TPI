import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict

from sqlalchemy import JSON, Boolean, DateTime, Enum, ForeignKey, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class ParametroTarifa(Base):
    __tablename__ = "parametros_tarifa"

    tipo_vehiculo: Mapped[str] = mapped_column(
        Enum("auto", "moto", name="tipo_vehiculo_enum"),
        primary_key=True,
    )
    base: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    por_km: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    por_min: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    minima: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    cargo_cancelacion: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    comision_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False)
    actualizado_en: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tipo_vehiculo": self.tipo_vehiculo,
            "base": float(self.base),
            "por_km": float(self.por_km),
            "por_min": float(self.por_min),
            "minima": float(self.minima),
            "cargo_cancelacion": float(self.cargo_cancelacion),
            "comision_pct": float(self.comision_pct),
            "actualizado_en": self.actualizado_en,
        }


class ReglaTarifa(Base):
    __tablename__ = "reglas_tarifa"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    tipo_vehiculo: Mapped[str] = mapped_column(
        Enum("auto", "moto", name="regla_tipo_vehiculo_enum"),
        nullable=False,
    )
    tarifa_base: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    precio_por_km: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    precio_por_minuto: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    tarifa_minima: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    cargo_cancelacion: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=0
    )
    activa: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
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
            "tipo_vehiculo": self.tipo_vehiculo,
            "tarifa_base": float(self.tarifa_base),
            "precio_por_km": float(self.precio_por_km),
            "precio_por_minuto": float(self.precio_por_minuto),
            "tarifa_minima": float(self.tarifa_minima),
            "cargo_cancelacion": float(self.cargo_cancelacion),
            "activa": bool(self.activa),
        }


class TarifaFinal(Base):
    __tablename__ = "tarifas_finales"

    viaje_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    regla_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("reglas_tarifa.id", name="fk_tarifas_finales_regla"),
        nullable=False,
    )
    moneda: Mapped[str] = mapped_column(String(3), nullable=False, default="ARS")
    desglose: Mapped[Dict[str, Any]] = mapped_column(JSON, nullable=False)
    calculada_en: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        server_default=func.now(),
    )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "viaje_id": self.viaje_id,
            "regla_id": self.regla_id,
            "moneda": self.moneda,
            "desglose": self.desglose,
            "calculada_en": self.calculada_en,
        }
