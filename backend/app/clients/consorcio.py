"""
Clientes HTTP resilientes hacia los módulos externos del consorcio (RNF-07 / RNF-13):
- M1 (Keycloak): obtención de tokens M2M (`client_credentials`) con caché en memoria.
- M4 (Ubicación): consulta de distancia y duración estimadas de ruta.
- M6 (Viajes): verificación de existencia y estado del viaje.
- M8 (Notificaciones / Comprobantes): consulta de estado o comprobantes generados.
- M9 (Reservas): verificación de existencia y estado de la reserva.

Todos los clientes reutilizan `ClienteHttpResiliente` (timeout, reintentos con
backoff exponencial, Circuit Breaker y propagación de `X-Correlation-ID`).
Si la URL de un módulo está vacía, la integración queda deshabilitada (`habilitada=False`).
"""
import logging
import threading
import time
from typing import Any, Callable, Dict, Optional

import httpx

from app.core.config import settings
from app.core.errors import ProblemaDominioError
from app.core.resiliencia import (
    CircuitBreaker,
    ClienteHttpResiliente,
    DependenciaNoDisponibleError,
)

logger = logging.getLogger("m7.clients.consorcio")


class TokenServicioM1:
    """Obtiene y cachea tokens JWT de servicio (`client_credentials`) contra Keycloak M1."""

    def __init__(
        self,
        token_url: Optional[str] = None,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        timeout_segundos: Optional[float] = None,
        transport: Optional[httpx.BaseTransport] = None,
        reloj: Callable[[], float] = time.monotonic,
    ) -> None:
        self._token_url_override = token_url
        self._client_id_override = client_id
        self._client_secret_override = client_secret
        self._timeout_override = timeout_segundos
        self._transport = transport
        self._reloj = reloj
        self._lock = threading.Lock()
        self._access_token: Optional[str] = None
        self._expira_en: float = 0.0

    @property
    def token_url(self) -> str:
        url = (
            self._token_url_override
            if self._token_url_override is not None
            else settings.KEYCLOAK_TOKEN_URL
        )
        return url.strip()

    @property
    def client_id(self) -> str:
        cid = (
            self._client_id_override
            if self._client_id_override is not None
            else settings.M7_CLIENT_ID
        )
        return cid.strip()

    @property
    def client_secret(self) -> str:
        secret = (
            self._client_secret_override
            if self._client_secret_override is not None
            else settings.M7_CLIENT_SECRET
        )
        return secret.strip()

    def obtener_token(self) -> Optional[str]:
        """Devuelve un Bearer token vigente de M1 o None si no hay credenciales configuradas."""
        if not self.token_url or not self.client_id or not self.client_secret:
            return None

        with self._lock:
            ahora = self._reloj()
            if self._access_token and ahora < (self._expira_en - 15.0):
                return self._access_token

            timeout = (
                self._timeout_override
                if self._timeout_override is not None
                else settings.HTTP_TIMEOUT_SEGUNDOS
            )
            try:
                with httpx.Client(
                    transport=self._transport, timeout=httpx.Timeout(timeout)
                ) as client:
                    resp = client.post(
                        self.token_url,
                        data={
                            "grant_type": "client_credentials",
                            "client_id": self.client_id,
                            "client_secret": self.client_secret,
                        },
                    )
                if resp.status_code >= 400:
                    logger.warning(
                        "M1 Keycloak devolvió HTTP %d al solicitar token M2M",
                        resp.status_code,
                    )
                    return None
                cuerpo = resp.json()
                token = cuerpo.get("access_token")
                if not token:
                    return None
                expires_in = float(cuerpo.get("expires_in", 60))
                self._access_token = str(token)
                self._expira_en = ahora + max(10.0, expires_in)
                return self._access_token
            except httpx.HTTPError as exc:
                logger.warning("Error consultando token M2M en M1 Keycloak: %s", exc)
                return None

    def limpiar_cache(self) -> None:
        with self._lock:
            self._access_token = None
            self._expira_en = 0.0


class _ClienteModuloBase:
    """Base común con resiliencia, autorización M2M y mapeo de errores del consorcio."""

    def __init__(
        self,
        nombre: str,
        setting_url_attr: str,
        base_url: Optional[str] = None,
        timeout_segundos: Optional[float] = None,
        max_reintentos: Optional[int] = None,
        backoff_base_segundos: Optional[float] = None,
        circuit_breaker: Optional[CircuitBreaker] = None,
        token_provider: Optional[TokenServicioM1] = None,
        transport: Optional[httpx.BaseTransport] = None,
        esperar: Optional[Callable[[float], None]] = None,
    ) -> None:
        self.nombre = nombre
        self._setting_url_attr = setting_url_attr
        self._base_url_override = base_url
        self._timeout_override = timeout_segundos
        self._reintentos_override = max_reintentos
        self._backoff_override = backoff_base_segundos
        self.circuit_breaker = circuit_breaker or CircuitBreaker(
            nombre=nombre,
            umbral_fallos=settings.CIRCUIT_BREAKER_FALLOS_MAX,
            tiempo_reset_segundos=settings.CIRCUIT_BREAKER_RESET_SEGUNDOS,
        )
        self._token_provider = token_provider
        self._transport = transport
        self._esperar = esperar

    @property
    def base_url(self) -> str:
        raw = (
            self._base_url_override
            if self._base_url_override is not None
            else getattr(settings, self._setting_url_attr, "")
        )
        return str(raw or "").strip().rstrip("/")

    @property
    def habilitada(self) -> bool:
        return bool(self.base_url)

    def _construir_cliente(self) -> ClienteHttpResiliente:
        kwargs: Dict[str, Any] = {
            "nombre": self.nombre,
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

    def _headers_auth(self) -> Dict[str, str]:
        if self._token_provider is None:
            return {}
        token = self._token_provider.obtener_token()
        return {"Authorization": f"Bearer {token}"} if token else {}

    def _get_json(
        self,
        ruta: str,
        params: Optional[Dict[str, Any]] = None,
        recurso_etiqueta: Optional[str] = None,
    ) -> Dict[str, Any]:
        resp = self._construir_cliente().solicitar(
            "GET",
            ruta,
            headers=self._headers_auth(),
            params=params,
        )
        if resp.status_code == 404:
            raise ProblemaDominioError(
                status=422,
                title=f"Recurso inexistente en {self.nombre}",
                detail=f"{self.nombre} informó que '{recurso_etiqueta or ruta}' no existe.",
                tipo="/errores/recurso-externo-inexistente",
            )
        if resp.status_code >= 400:
            raise DependenciaNoDisponibleError(
                servicio=self.nombre,
                detail=f"{self.nombre} rechazó la consulta con HTTP {resp.status_code}",
                retry_after=5,
            )
        return resp.json()


class UbicacionM4Client(_ClienteModuloBase):
    """Cliente resiliente hacia M4 (Ubicación y Rutas)."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(
            nombre="m4-ubicacion",
            setting_url_attr="M4_UBICACION_URL",
            **kwargs,
        )

    def estimar_ruta(
        self,
        origen_lat: float,
        origen_lng: float,
        destino_lat: float,
        destino_lng: float,
        tipo_vehiculo: str = "auto",
    ) -> Dict[str, float]:
        """Consulta distancia y duración estimada en M4."""
        datos = self._get_json(
            "/api/v1/rutas/estimacion",
            params={
                "origen_lat": origen_lat,
                "origen_lng": origen_lng,
                "destino_lat": destino_lat,
                "destino_lng": destino_lng,
                "tipo_vehiculo": tipo_vehiculo,
            },
            recurso_etiqueta="rutas/estimacion",
        )
        distancia = datos.get("distancia_km", datos.get("distance_km"))
        duracion = datos.get(
            "duracion_min",
            datos.get("duracion_estimada_min", datos.get("duration_min")),
        )
        if distancia is None or duracion is None:
            raise DependenciaNoDisponibleError(
                servicio=self.nombre,
                detail="M4 devolvió una respuesta sin distancia_km o duracion_min.",
            )
        return {
            "distancia_km": float(distancia),
            "duracion_min": float(duracion),
        }


class ViajesM6Client(_ClienteModuloBase):
    """Cliente resiliente hacia M6 (Gestión de Viajes)."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(
            nombre="m6-viajes",
            setting_url_attr="M6_VIAJES_URL",
            **kwargs,
        )

    def obtener_viaje(self, viaje_id: str) -> Dict[str, Any]:
        """Consulta un viaje en M6 para validar existencia y estado."""
        return self._get_json(
            f"/api/v1/viajes/{viaje_id}",
            recurso_etiqueta=f"viaje:{viaje_id}",
        )


class ReservasM9Client(_ClienteModuloBase):
    """Cliente resiliente hacia M9 (Gestión de Reservas)."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(
            nombre="m9-reservas",
            setting_url_attr="M9_RESERVAS_URL",
            **kwargs,
        )

    def obtener_reserva(self, reserva_id: str) -> Dict[str, Any]:
        """Consulta una reserva en M9 para validar existencia y estado."""
        return self._get_json(
            f"/api/v1/reservas/{reserva_id}",
            recurso_etiqueta=f"reserva:{reserva_id}",
        )


class NotificacionesM8Client(_ClienteModuloBase):
    """Cliente resiliente hacia M8 (Comprobantes y Notificaciones)."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(
            nombre="m8-notificaciones",
            setting_url_attr="M8_NOTIFICACIONES_URL",
            **kwargs,
        )

    def obtener_comprobante_por_pago(self, pago_id: str) -> Dict[str, Any]:
        """Consulta en M8 el comprobante o notificación generada para un pago."""
        return self._get_json(
            f"/api/v1/comprobantes/pagos/{pago_id}",
            recurso_etiqueta=f"comprobante:{pago_id}",
        )


token_m1_provider = TokenServicioM1()
ubicacion_m4_client = UbicacionM4Client(token_provider=token_m1_provider)
viajes_m6_client = ViajesM6Client(token_provider=token_m1_provider)
reservas_m9_client = ReservasM9Client(token_provider=token_m1_provider)
notificaciones_m8_client = NotificacionesM8Client(token_provider=token_m1_provider)

