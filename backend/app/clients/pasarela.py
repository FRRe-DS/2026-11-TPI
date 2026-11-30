"""
Cliente resiliente hacia la pasarela de pagos externa (RNF-13).

- Si `PASARELA_PAGO_URL` está configurada, invoca la pasarela usando
  `ClienteHttpResiliente` (timeout configurable, reintentos con backoff exponencial
  y Circuit Breaker).
- Si `PASARELA_PAGO_URL` está vacía (desarrollo local / entorno sin pasarela externa),
  opera en modo simulado local devolviendo aprobación inmediata.
"""
from typing import Any, Callable, Dict, Optional

from fastapi import HTTPException
import httpx

from app.core.config import settings
from app.core.resiliencia import CircuitBreaker, ClienteHttpResiliente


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
    ) -> None:
        self._base_url_override = base_url
        self._timeout_override = timeout_segundos
        self._reintentos_override = max_reintentos
        self._backoff_override = backoff_base_segundos
        self.circuit_breaker = circuit_breaker or CircuitBreaker(
            nombre="pasarela",
            umbral_fallos=settings.CIRCUIT_BREAKER_FALLOS_MAX,
            tiempo_reset_segundos=settings.CIRCUIT_BREAKER_RESET_SEGUNDOS,
        )
        self._transport = transport
        self._esperar = esperar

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
            raise HTTPException(
                status_code=422,
                detail="M7_PASARELA_RECHAZO_OPERACION",
            )
        if not respuesta.content:
            return {"modo": "externo", "estado": "aprobado"}
        return respuesta.json()

    def autorizar(
        self,
        viaje_id: str,
        cliente_id: str,
        monto: float,
        idempotency_key: str,
    ) -> Dict[str, Any]:
        """Solicita autorización de fondos a la pasarela externa (o simula si no está configurada)."""
        return self._ejecutar(
            "/autorizaciones",
            {
                "viaje_id": viaje_id,
                "cliente_id": cliente_id,
                "monto": monto,
            },
            idempotency_key=idempotency_key,
        )

    def capturar(
        self,
        pago_id: str,
        monto_final: float,
        idempotency_key: str,
    ) -> Dict[str, Any]:
        """Solicita captura definitiva del cobro a la pasarela externa."""
        return self._ejecutar(
            "/capturas",
            {
                "pago_id": pago_id,
                "monto_final": monto_final,
            },
            idempotency_key=idempotency_key,
        )

    def reintegrar(
        self,
        pago_id: str,
        monto: float,
        motivo: str,
        idempotency_key: str,
    ) -> Dict[str, Any]:
        """Solicita reintegro total o parcial a la pasarela externa."""
        return self._ejecutar(
            "/reintegros",
            {
                "pago_id": pago_id,
                "monto": monto,
                "motivo": motivo,
            },
            idempotency_key=idempotency_key,
        )


pasarela_client = PasarelaPagoClient()
