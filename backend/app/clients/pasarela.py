"""
Cliente resiliente hacia la pasarela de pagos externa (RNF-06, RNF-13).

Modos de operación:
- Simulado: si `PASARELA_PAGO_URL` está vacía (desarrollo local / CI), devuelve
  aprobación inmediata sin salir de M7.
- Genérico: contrato propio `POST /autorizaciones`, `/capturas`, `/reintegros`.
- Mercado Pago: API REST `/v1/payments` (sin SDK oficial). Se activa con
  `PASARELA_PROVEEDOR=mercadopago`, o en `auto` cuando `PASARELA_PAGO_URL` apunta a
  mercadopago.com y existe `MP_ACCESS_TOKEN`.

Todos los modos externos usan `ClienteHttpResiliente`: timeout configurable,
reintentos con backoff exponencial (429/5xx), Circuit Breaker (503 RFC 9457 con
`Retry-After`) y propagación de headers de correlación.
"""
import logging
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlparse

from fastapi import HTTPException
import httpx

from app.core.config import settings
from app.core.resiliencia import CircuitBreaker, ClienteHttpResiliente
from app.core.trazabilidad import redactar_texto_sensible

# Estados de un pago en Mercado Pago -> estado M7
MP_ESTADOS_APROBADOS = frozenset({"approved"})
MP_ESTADOS_PENDIENTES = frozenset({"authorized", "in_process", "pending", "in_mediation"})
MP_ESTADOS_RECHAZADOS = frozenset({"rejected", "cancelled"})

PREFIJO_TOKEN_MP = "mp"
PAYMENT_METHOD_ID_FALLBACK = "visa"

DETALLE_RECHAZO = "M7_PASARELA_RECHAZO_OPERACION"

DOMINIO_MP = "mercadopago.com"

logger = logging.getLogger("m7.clients.pasarela")


def _registrar_error_mp(metodo: str, ruta: str, respuesta: httpx.Response) -> None:
    """
    Deja en el log el motivo de un 4xx/5xx de Mercado Pago (mensaje y códigos de `cause`),
    redactado (RNF-19): sin él, un 400 por un dato mal configurado es indistinguible de un rechazo.
    """
    try:
        cuerpo = respuesta.json()
    except ValueError:
        cuerpo = {}
    if not isinstance(cuerpo, dict):
        cuerpo = {}
    causas = cuerpo.get("cause") if isinstance(cuerpo.get("cause"), list) else []
    detalle_causas = "; ".join(
        f"{c.get('code')}: {c.get('description')}" for c in causas if isinstance(c, dict)
    )
    logger.warning(
        redactar_texto_sensible(
            f"Mercado Pago {metodo} {ruta} -> {respuesta.status_code}: "
            f"{cuerpo.get('message') or cuerpo.get('error') or 'sin mensaje'}"
            + (f" [{detalle_causas}]" if detalle_causas else "")
        )
    )


def _es_host_mercadopago(url: str) -> bool:
    """
    True si el host de `url` es mercadopago.com o un subdominio suyo.

    Compara el host parseado (no una subcadena de la URL), así
    `https://evil.com/mercadopago.com` o `https://mercadopago.com.evil.com`
    no activan el modo Mercado Pago ni reciben el access token.
    """
    host = (urlparse((url or "").strip()).hostname or "").lower()
    return host == DOMINIO_MP or host.endswith("." + DOMINIO_MP)


def parsear_token_pasarela(
    token_pasarela: str,
    payment_method_id_fallback: str = PAYMENT_METHOD_ID_FALLBACK,
) -> Dict[str, Optional[str]]:
    """
    Interpreta el `token_pasarela` guardado en `medios_pago_contrato`.

    - Estructurado (Checkout Bricks): `mp|<card_token>|<payment_method_id>[|<issuer_id>]`.
    - Simple: `<card_token>`; `payment_method_id` usa el fallback (por defecto `visa`).
    """
    valor = (token_pasarela or "").strip()
    partes = valor.split("|")
    if len(partes) >= 2 and partes[0] == PREFIJO_TOKEN_MP:
        card_token = partes[1].strip()
        payment_method_id = (partes[2].strip() if len(partes) > 2 else "") or payment_method_id_fallback
        issuer_id = (partes[3].strip() if len(partes) > 3 else "") or None
    else:
        card_token = valor
        payment_method_id = payment_method_id_fallback
        issuer_id = None
    if not card_token:
        raise ValueError("token_pasarela vacío o mal formado")
    return {
        "card_token": card_token,
        "payment_method_id": payment_method_id,
        "issuer_id": issuer_id,
    }


def traducir_estado_mercadopago(mp_status: Optional[str]) -> str:
    """Mapea el `status` de un pago de Mercado Pago al estado de M7."""
    estado = (mp_status or "").strip().lower()
    if estado in MP_ESTADOS_APROBADOS:
        return "aprobado"
    if estado in MP_ESTADOS_RECHAZADOS:
        return "rechazado"
    return "pendiente"


class PasarelaPagoClient:
    """Cliente de pasarela de pago protegido con timeout, reintentos y Circuit Breaker."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        timeout_segundos: Optional[float] = None,
        max_reintentos: Optional[int] = None,
        backoff_base_segundos: Optional[float] = None,
        circuit_breaker: Optional[CircuitBreaker] = None,
        transport: Optional[httpx.BaseTransport] = None,
        esperar: Optional[Callable[[float], None]] = None,
        proveedor: Optional[str] = None,
        access_token: Optional[str] = None,
    ) -> None:
        self._base_url_override = base_url
        self._timeout_override = timeout_segundos
        self._reintentos_override = max_reintentos
        self._backoff_override = backoff_base_segundos
        self._proveedor_override = proveedor
        self._access_token_override = access_token
        self.circuit_breaker = circuit_breaker or CircuitBreaker(
            nombre="pasarela",
            umbral_fallos=settings.CIRCUIT_BREAKER_FALLOS_MAX,
            tiempo_reset_segundos=settings.CIRCUIT_BREAKER_RESET_SEGUNDOS,
        )
        self._transport = transport
        self._esperar = esperar

    # ------------------------------------------------------------------ config

    @property
    def base_url(self) -> str:
        url = (
            self._base_url_override
            if self._base_url_override is not None
            else settings.PASARELA_PAGO_URL
        )
        return url.strip()

    @property
    def habilitada(self) -> bool:
        return bool(self.base_url)

    @property
    def proveedor(self) -> str:
        valor = (
            self._proveedor_override
            if self._proveedor_override is not None
            else settings.PASARELA_PROVEEDOR
        )
        return (valor or "auto").strip().lower()

    @property
    def access_token(self) -> str:
        valor = (
            self._access_token_override
            if self._access_token_override is not None
            else settings.MP_ACCESS_TOKEN
        )
        return (valor or "").strip()

    @property
    def es_mercadopago(self) -> bool:
        """True si las operaciones van contra la API REST de Mercado Pago."""
        if not self.habilitada:
            return False
        if self.proveedor == "mercadopago":
            return True
        return (
            self.proveedor == "auto"
            and _es_host_mercadopago(self.base_url)
            and bool(self.access_token)
        )

    def _construir_cliente(self) -> ClienteHttpResiliente:
        kwargs: Dict[str, Any] = {
            "nombre": "pasarela",
            "base_url": self.base_url,
            "timeout_segundos": (
                self._timeout_override
                if self._timeout_override is not None
                else settings.HTTP_TIMEOUT_SEGUNDOS
            ),
            "max_reintentos": (
                self._reintentos_override
                if self._reintentos_override is not None
                else settings.HTTP_MAX_REINTENTOS
            ),
            "backoff_base_segundos": (
                self._backoff_override
                if self._backoff_override is not None
                else settings.HTTP_BACKOFF_BASE_SEGUNDOS
            ),
            "circuit_breaker": self.circuit_breaker,
            "transport": self._transport,
        }
        if self._esperar is not None:
            kwargs["esperar"] = self._esperar
        return ClienteHttpResiliente(**kwargs)

    # ------------------------------------------------------------ modo genérico

    def _ejecutar(
        self,
        ruta: str,
        payload: Dict[str, Any],
        idempotency_key: str,
    ) -> Dict[str, Any]:
        if not self.habilitada:
            return {"modo": "simulado", "estado": "aprobado"}

        respuesta = self._construir_cliente().solicitar(
            "POST",
            ruta,
            json_body=payload,
            idempotency_key=idempotency_key,
        )
        if respuesta.status_code >= 400:
            raise HTTPException(status_code=422, detail=DETALLE_RECHAZO)
        if not respuesta.content:
            return {"modo": "externo", "estado": "aprobado"}
        return respuesta.json()

    # ------------------------------------------------------- modo Mercado Pago

    def _mp_headers(self, idempotency_key: Optional[str]) -> Dict[str, str]:
        headers = {"Authorization": f"Bearer {self.access_token}"}
        if idempotency_key:
            # Mercado Pago exige la variante con `X-` en POST /v1/payments y refunds.
            headers["X-Idempotency-Key"] = idempotency_key
        return headers

    def _mp_solicitar(
        self,
        metodo: str,
        ruta: str,
        payload: Optional[Dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        respuesta = self._construir_cliente().solicitar(
            metodo,
            ruta,
            json_body=payload,
            headers=self._mp_headers(idempotency_key),
        )
        if respuesta.status_code >= 400:
            _registrar_error_mp(metodo, ruta, respuesta)
            raise HTTPException(status_code=422, detail=DETALLE_RECHAZO)
        if not respuesta.content:
            return {}
        return respuesta.json()

    @staticmethod
    def _resultado_pago_mp(body: Dict[str, Any]) -> Dict[str, Any]:
        mp_status = body.get("status")
        estado_m7 = traducir_estado_mercadopago(mp_status)
        if estado_m7 == "rechazado":
            raise HTTPException(status_code=422, detail=DETALLE_RECHAZO)
        return {
            "modo": "mercadopago",
            "estado": estado_m7,
            "mp_status": mp_status,
            "referencia_externa": str(body.get("id")) if body.get("id") is not None else None,
        }

    # ------------------------------------------------------------- operaciones

    def autorizar(
        self,
        viaje_id: str,
        cliente_id: str,
        monto: float,
        idempotency_key: str,
        *,
        token_pasarela: Optional[str] = None,
        external_reference: Optional[str] = None,
        capture: Optional[bool] = None,
        descripcion: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Solicita autorización (o cobro inmediato) a la pasarela, o simula si no está configurada."""
        if not self.es_mercadopago:
            return self._ejecutar(
                "/autorizaciones",
                {
                    "viaje_id": viaje_id,
                    "cliente_id": cliente_id,
                    "monto": monto,
                },
                idempotency_key=idempotency_key,
            )

        if not token_pasarela:
            raise HTTPException(status_code=422, detail=DETALLE_RECHAZO)
        try:
            token = parsear_token_pasarela(token_pasarela)
        except ValueError:
            raise HTTPException(status_code=422, detail=DETALLE_RECHAZO) from None

        payload: Dict[str, Any] = {
            "transaction_amount": round(float(monto), 2),
            "token": token["card_token"],
            "payment_method_id": token["payment_method_id"],
            "installments": 1,
            "capture": settings.MP_CAPTURE_INMEDIATO if capture is None else bool(capture),
            "description": descripcion or f"Viaje M7 {viaje_id}",
            "external_reference": external_reference or viaje_id,
            "payer": {"email": settings.MP_DEFAULT_PAYER_EMAIL},
        }
        if token["issuer_id"]:
            payload["issuer_id"] = token["issuer_id"]
        if settings.MP_NOTIFICATION_URL:
            payload["notification_url"] = settings.MP_NOTIFICATION_URL

        body = self._mp_solicitar("POST", "/v1/payments", payload, idempotency_key)
        return self._resultado_pago_mp(body)

    def capturar(
        self,
        pago_id: str,
        monto_final: float,
        idempotency_key: str,
        *,
        referencia_externa: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Solicita la captura definitiva de un cobro pre-autorizado."""
        if not self.es_mercadopago:
            return self._ejecutar(
                "/capturas",
                {
                    "pago_id": pago_id,
                    "monto_final": monto_final,
                },
                idempotency_key=idempotency_key,
            )
        body = self._mp_solicitar(
            "PUT",
            f"/v1/payments/{referencia_externa or pago_id}",
            {"capture": True, "transaction_amount": round(float(monto_final), 2)},
            idempotency_key,
        )
        return self._resultado_pago_mp(body)

    def cancelar_autorizacion(
        self,
        pago_id: str,
        idempotency_key: str,
        *,
        referencia_externa: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Libera una pre-autorización que no se va a capturar."""
        if not self.es_mercadopago:
            return self._ejecutar(
                "/cancelaciones",
                {"pago_id": pago_id},
                idempotency_key=idempotency_key,
            )
        body = self._mp_solicitar(
            "PUT",
            f"/v1/payments/{referencia_externa or pago_id}",
            {"status": "cancelled"},
            idempotency_key,
        )
        return {
            "modo": "mercadopago",
            "estado": "cancelado",
            "mp_status": body.get("status"),
            "referencia_externa": str(body.get("id")) if body.get("id") is not None else None,
        }

    def reintegrar(
        self,
        pago_id: str,
        monto: float,
        motivo: str,
        idempotency_key: str,
        *,
        referencia_externa: Optional[str] = None,
        es_total: bool = False,
    ) -> Dict[str, Any]:
        """Solicita reintegro total o parcial a la pasarela externa."""
        if not self.es_mercadopago:
            return self._ejecutar(
                "/reintegros",
                {
                    "pago_id": pago_id,
                    "monto": monto,
                    "motivo": motivo,
                },
                idempotency_key=idempotency_key,
            )
        payload: Dict[str, Any] = {} if es_total else {"amount": round(float(monto), 2)}
        body = self._mp_solicitar(
            "POST",
            f"/v1/payments/{referencia_externa or pago_id}/refunds",
            payload,
            idempotency_key,
        )
        return {
            "modo": "mercadopago",
            "estado": "aprobado",
            "mp_status": body.get("status"),
            "referencia_externa": str(body.get("id")) if body.get("id") is not None else None,
        }

    def consultar_pago(self, mp_payment_id: str) -> Dict[str, Any]:
        """Consulta el estado real de un pago en Mercado Pago (lo usa el webhook)."""
        if not self.es_mercadopago:
            raise HTTPException(status_code=422, detail=DETALLE_RECHAZO)
        return self._mp_solicitar("GET", f"/v1/payments/{mp_payment_id}")


pasarela_client = PasarelaPagoClient()
