"""
Webhook nativo de Mercado Pago: POST /api/v1/pagos/webhooks/mercadopago.

Queda fuera del contrato oficial (`include_in_schema=False`): el endpoint oficial
`POST /api/v1/pagos/webhooks/pasarela` (AvisoPasarelaV1 + X-Webhook-Secret) no cambia.

- Sin JWT: lo llama Mercado Pago.
- Si `MP_WEBHOOK_SECRET` está configurado, exige firma `x-signature` HMAC-SHA256 válida (401).
- Nunca confía en el cuerpo: consulta el estado real con GET /v1/payments/{id}.
"""
import json
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import settings
from app.db.session import get_db
from app.services import pagos_v1

router = APIRouter(prefix="/api/v1", tags=["Pagos"])


def _leer_json(cuerpo: bytes) -> Dict[str, Any]:
    if not cuerpo:
        return {}
    try:
        datos = json.loads(cuerpo)
    except (ValueError, UnicodeDecodeError):
        return {}
    return datos if isinstance(datos, dict) else {}


@router.post("/pagos/webhooks/mercadopago", include_in_schema=False)
async def webhook_mercadopago(
    request: Request,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Recibe notificaciones de Mercado Pago y actualiza el pago según su estado real."""
    cuerpo = _leer_json(await request.body())
    datos_cuerpo = cuerpo.get("data") if isinstance(cuerpo.get("data"), dict) else {}
    query = request.query_params

    data_id: Optional[str] = (
        query.get("data.id") or query.get("id") or datos_cuerpo.get("id")
    )
    data_id = str(data_id) if data_id is not None else None
    tipo: Optional[str] = query.get("type") or query.get("topic") or cuerpo.get("type")

    if settings.MP_WEBHOOK_SECRET and not pagos_v1.firma_mercadopago_valida(
        request.headers.get("x-signature"),
        request.headers.get("x-request-id"),
        data_id,
        settings.MP_WEBHOOK_SECRET,
    ):
        raise StarletteHTTPException(
            status_code=401,
            detail="Firma de Mercado Pago ausente o inválida.",
        )

    return await run_in_threadpool(
        pagos_v1.procesar_webhook_mercadopago_v1, tipo, data_id, db
    )
