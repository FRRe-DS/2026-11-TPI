"""Tests unitarios de la base transversal del contrato oficial /api/v1/ (Etapa 1)."""
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import settings
from app.core.contrato_utils import (
    calcular_hash_cuerpo,
    completar_idempotencia,
    construir_pagina,
    exigir_idempotency_key,
    reservar_idempotencia,
)
from app.core.errors import ProblemaDominioError
from app.core.security import validar_webhook_secret, verificar_dueno_recurso
from app.db.session import Base
from app.models.idempotencia import ClaveIdempotencia


def _crear_sesion_memoria():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def test_construir_pagina():
    pag = construir_pagina(items=["a", "b"], total_elementos=45, page=1, size=20)
    assert pag == {
        "page": 1,
        "size": 20,
        "total_elementos": 45,
        "total_paginas": 3,
        "items": ["a", "b"],
    }


def test_construir_pagina_vacia():
    pag = construir_pagina(items=[], total_elementos=0, page=0, size=20)
    assert pag["total_paginas"] == 0
    assert pag["items"] == []


def test_exigir_idempotency_key():
    assert exigir_idempotency_key("  clave-123  ") == "clave-123"
    with pytest.raises(HTTPException) as exc_none:
        exigir_idempotency_key(None)
    assert exc_none.value.status_code == 400

    with pytest.raises(HTTPException) as exc_empty:
        exigir_idempotency_key("   ")
    assert exc_empty.value.status_code == 400


def test_idempotencia_flujo_completo_200_422_409():
    db = _crear_sesion_memoria()
    body_a = {"monto": 1000, "metodo": "efectivo"}
    body_b = {"monto": 2000, "metodo": "efectivo"}
    hash_a = calcular_hash_cuerpo(body_a)
    hash_b = calcular_hash_cuerpo(body_b)

    # 1. Primera reserva -> None (puede continuar)
    res = reservar_idempotencia(db, ClaveIdempotencia, "key-1", "POST /api/v1/pagos", hash_a)
    assert res is None
    db.commit()

    # 2. Llamada concurrente mientras está en_proceso -> 409
    with pytest.raises(ProblemaDominioError) as exc_409:
        reservar_idempotencia(db, ClaveIdempotencia, "key-1", "POST /api/v1/pagos", hash_a)
    assert exc_409.value.status == 409

    # 3. Completar operación
    completar_idempotencia(db, ClaveIdempotencia, "key-1", 201, {"id": "pago-1", "estado": "aprobado"})
    db.commit()

    # 4. Reintento con misma clave y mismo cuerpo -> 200 con respuesta original
    res_rep = reservar_idempotencia(db, ClaveIdempotencia, "key-1", "POST /api/v1/pagos", hash_a)
    assert res_rep is not None
    assert res_rep.status_code == 200
    assert b'"id":"pago-1"' in res_rep.body

    # 5. Reintento con misma clave y distinto cuerpo -> 422 /errores/idempotency-key-reusada
    with pytest.raises(ProblemaDominioError) as exc_422:
        reservar_idempotencia(db, ClaveIdempotencia, "key-1", "POST /api/v1/pagos", hash_b)
    assert exc_422.value.status == 422
    assert exc_422.value.tipo == "/errores/idempotency-key-reusada"


def test_validar_webhook_secret(monkeypatch):
    monkeypatch.setattr(settings, "WEBHOOK_PASARELA_SECRET", "secreto-super-seguro")
    assert validar_webhook_secret("secreto-super-seguro") == "secreto-super-seguro"

    with pytest.raises(StarletteHTTPException) as exc_missing:
        validar_webhook_secret(None)
    assert exc_missing.value.status_code == 401

    with pytest.raises(StarletteHTTPException) as exc_bad:
        validar_webhook_secret("incorrecto")
    assert exc_bad.value.status_code == 401


def test_verificar_dueno_recurso(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_DISABLED", False)

    usuario_cliente = {
        "sub": "cli-1",
        "scopes": ["pagos:read"],
        "payload": {"realm_access": {"roles": ["CLIENTE"]}},
    }
    # Dueño coincide -> OK
    verificar_dueno_recurso(usuario_cliente, "cli-1", "CLIENTE")

    # Dueño distinto -> 403
    with pytest.raises(StarletteHTTPException) as exc_403:
        verificar_dueno_recurso(usuario_cliente, "cli-2", "CLIENTE")
    assert exc_403.value.status_code == 403

    # Operador puede ver cualquier cliente -> OK
    usuario_op = {
        "sub": "op-1",
        "scopes": ["pagos:read"],
        "payload": {"realm_access": {"roles": ["OPERADOR"]}},
    }
    verificar_dueno_recurso(usuario_op, "cli-2", "CLIENTE")
