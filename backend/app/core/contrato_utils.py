"""
Utilidades transversales del contrato oficial /api/v1/ (Etapa 1):
- Paginación estándar: page (desde 0), size (default 20, máx. 100).
- Idempotencia por encabezado `Idempotency-Key` con hash SHA-256 del cuerpo:
  - misma clave + mismo cuerpo -> 200 con la respuesta original;
  - misma clave + cuerpo distinto -> 422 (/errores/idempotency-key-reusada);
  - clave en procesamiento concurrente -> 409.
"""
import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Optional, Sequence

from fastapi import Header, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import ProblemaDominioError


# ==============================================================================
# 1. Paginación estándar del contrato
# ==============================================================================

@dataclass(frozen=True)
class PaginacionParams:
    """Parámetros de paginación validados según el contrato oficial."""

    page: int
    size: int

    @property
    def offset(self) -> int:
        return self.page * self.size


def obtener_paginacion(
    page: int = Query(default=0, ge=0, description="Número de página, desde 0."),
    size: int = Query(default=20, ge=1, le=100, description="Elementos por página (máx. 100)."),
) -> PaginacionParams:
    """Dependencia FastAPI para extraer y validar `page` y `size`."""
    return PaginacionParams(page=page, size=size)


def construir_pagina(
    items: Sequence[Any],
    total_elementos: int,
    page: int,
    size: int,
) -> Dict[str, Any]:
    """Construye la estructura estándar de respuesta paginada del contrato."""
    total_paginas = math.ceil(total_elementos / size) if total_elementos > 0 else 0
    return {
        "page": page,
        "size": size,
        "total_elementos": total_elementos,
        "total_paginas": total_paginas,
        "items": list(items),
    }


# ==============================================================================
# 2. Idempotencia por encabezado `Idempotency-Key` + SHA-256
# ==============================================================================

def exigir_idempotency_key(
    idempotency_key: Optional[str] = Header(
        default=None,
        alias="Idempotency-Key",
        description="Clave única de idempotencia (1 a 255 caracteres).",
    ),
) -> str:
    """Valida que `Idempotency-Key` esté presente y cumpla longitud 1..255."""
    if idempotency_key is None:
        raise HTTPException(
            status_code=400,
            detail="Falta el encabezado obligatorio Idempotency-Key",
        )
    clave = idempotency_key.strip()
    if not clave or len(clave) > 255:
        raise HTTPException(
            status_code=400,
            detail="El encabezado Idempotency-Key debe tener entre 1 y 255 caracteres",
        )
    return clave


def calcular_hash_cuerpo(datos: Any) -> str:
    """Calcula el hash SHA-256 determinista del cuerpo de la solicitud."""
    if isinstance(datos, BaseModel):
        serializable = datos.model_dump(mode="json")
    else:
        serializable = jsonable_encoder(datos)
    canonico = json.dumps(
        serializable,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonico.encode("utf-8")).hexdigest()


def _validar_registro_existente(
    registro: Any,
    request_hash: str,
) -> JSONResponse:
    """Evalúa un registro de idempotencia ya existente (200, 409 o 422)."""
    if registro.request_hash != request_hash:
        raise ProblemaDominioError(
            status=422,
            title="Idempotency-Key reusada con distinto cuerpo",
            detail="La clave Idempotency-Key ya fue utilizada con un cuerpo diferente.",
            tipo="/errores/idempotency-key-reusada",
        )

    if registro.estado == "en_proceso":
        raise ProblemaDominioError(
            status=409,
            title="Solicitud en proceso",
            detail="Ya existe una solicitud concurrente procesándose con esta Idempotency-Key.",
            tipo="/errores/idempotencia-en-proceso",
        )

    # Misma clave + mismo cuerpo + procesada -> siempre 200 con respuesta original
    return JSONResponse(
        status_code=200,
        content=registro.respuesta_json,
    )


def reservar_idempotencia(
    db: Session,
    modelo_idempotencia: Any,
    clave: str,
    endpoint: str,
    request_hash: str,
) -> Optional[JSONResponse]:
    """
    Verifica o reserva una `Idempotency-Key` en la base de datos.

    Retorna:
    - `JSONResponse` (status 200) si la operación ya fue completada con el mismo cuerpo.
    - `None` si la clave quedó reservada en estado `en_proceso` para continuar.
    Lanza:
    - `ProblemaDominioError(422)` si la clave se usó con un cuerpo distinto.
    - `ProblemaDominioError(409)` si otra solicitud concurrente la está procesando.
    """
    existente = db.scalar(
        select(modelo_idempotencia).where(modelo_idempotencia.clave == clave)
    )
    if existente is not None:
        return _validar_registro_existente(existente, request_hash)

    nuevo_registro = modelo_idempotencia(
        clave=clave,
        endpoint=endpoint,
        request_hash=request_hash,
        estado="en_proceso",
        status_code=None,
        respuesta_json=None,
        creado_en=datetime.now(),
    )
    db.add(nuevo_registro)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        concurrente = db.scalar(
            select(modelo_idempotencia).where(modelo_idempotencia.clave == clave)
        )
        if concurrente is not None:
            return _validar_registro_existente(concurrente, request_hash)
        raise ProblemaDominioError(
            status=409,
            title="Conflicto de idempotencia",
            detail="Conflicto concurrente al registrar Idempotency-Key.",
            tipo="/errores/idempotencia-en-proceso",
        ) from exc

    return None


def completar_idempotencia(
    db: Session,
    modelo_idempotencia: Any,
    clave: str,
    status_code: int,
    respuesta: Any,
) -> None:
    """Marca la clave reservada como `completada` y guarda la respuesta original."""
    registro = db.scalar(
        select(modelo_idempotencia).where(modelo_idempotencia.clave == clave)
    )
    if registro is not None:
        registro.estado = "completada"
        registro.status_code = status_code
        registro.respuesta_json = jsonable_encoder(respuesta)
        registro.actualizado_en = datetime.now()
