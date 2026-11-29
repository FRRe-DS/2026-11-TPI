from typing import Literal

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    """Estado de salud del microservicio M7."""

    status: Literal["ok"] = Field(
        default="ok",
        description="Indica que la API y la base de datos responden correctamente.",
        examples=["ok"],
    )
    service: str = Field(
        ...,
        description="Nombre identificador del microservicio.",
        examples=["M7 - Tarifas, Pagos y Liquidaciones"],
    )
