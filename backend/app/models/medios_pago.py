import uuid
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy import Boolean, DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class MedioPago(Base):
    __tablename__ = "medios_pago"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    cliente_id: Mapped[str] = mapped_column(String(36), nullable=False)
    tipo: Mapped[str] = mapped_column(String(20), nullable=False)
    alias: Mapped[str] = mapped_column(String(40), nullable=False)
    ultimos4: Mapped[Optional[str]] = mapped_column(String(4), nullable=True)
    predeterminado: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    creado_en: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        server_default=func.now(),
    )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "cliente_id": self.cliente_id,
            "tipo": self.tipo,
            "alias": self.alias,
            "ultimos4": self.ultimos4,
            "predeterminado": bool(self.predeterminado),
            "creado_en": self.creado_en,
        }


class MedioPagoContrato(Base):
    """Medio de pago del contrato oficial v1.1.0 (/api/v1/medios-pago, RF-7.2)."""

    __tablename__ = "medios_pago_contrato"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    cliente_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    tipo: Mapped[str] = mapped_column(String(20), nullable=False)
    token_pasarela: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    ultimos_4: Mapped[Optional[str]] = mapped_column(String(4), nullable=True)
    alias: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    predeterminado: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    activo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    creado_en: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        server_default=func.now(),
    )
    dado_de_baja_en: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    def to_dict(self) -> Dict[str, Any]:
        """Serializa el medio de pago sin exponer jamás `token_pasarela` (RNF-19)."""
        data: Dict[str, Any] = {
            "id": self.id,
            "cliente_id": self.cliente_id,
            "tipo": self.tipo,
            "predeterminado": bool(self.predeterminado),
            "creado_en": self.creado_en,
        }
        if self.ultimos_4 is not None:
            data["ultimos_4"] = self.ultimos_4
        if self.alias is not None:
            data["alias"] = self.alias
        return data

