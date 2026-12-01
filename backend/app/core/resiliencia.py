"""
Mecanismos de resiliencia activa para llamadas a dependencias externas (RNF-13).

Implementa:
- Timeouts estrictos configurables (sin bloqueos indefinidos).
- Reintentos limitados con backoff exponencial solo ante errores transitorios.
- Circuit Breaker thread-safe (CLOSED -> OPEN -> HALF_OPEN -> CLOSED).
- Excepción explícita `DependenciaNoDisponibleError` mapeada a HTTP 503 RFC 9457
  con encabezado `Retry-After`.
"""
from enum import Enum
import logging
import math
import threading
import time
from typing import Any, Callable, Dict, Optional

import httpx

from app.core.metricas import (
    aperturas_circuit_breaker,
    llamadas_dependencias,
    reintentos_dependencias,
)
from app.core.trazabilidad import obtener_headers_correlacion

logger = logging.getLogger("m7.resiliencia")

ESTADOS_HTTP_REINTENTABLES = frozenset({429, 500, 502, 503, 504})
BACKOFF_MAX_SEGUNDOS = 5.0


class EstadoCircuito(str, Enum):
    """Estados estándar de un Circuit Breaker."""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class DependenciaNoDisponibleError(Exception):
    """Error explícito cuando una dependencia externa no responde o su circuito está abierto."""

    def __init__(
        self,
        servicio: str,
        detail: str,
        retry_after: int = 5,
        tipo: Optional[str] = None,
    ) -> None:
        self.servicio = servicio
        self.status = 503
        self.title = "Dependencia externa no disponible"
        self.detail = detail
        self.retry_after = max(1, int(retry_after))
        self.tipo = tipo or f"/errores/{servicio}-no-disponible"
        super().__init__(detail)


class CircuitBreaker:
    """
    Circuit Breaker thread-safe para proteger a M7 frente a fallos en cascada.

    - En `CLOSED` permite solicitudes y cuenta fallos consecutivos.
    - Al alcanzar `umbral_fallos`, pasa a `OPEN` durante `tiempo_reset_segundos`
      y rechaza nuevas solicitudes inmediatamente (fail-fast).
    - Pasado `tiempo_reset_segundos`, pasa a `HALF_OPEN` y habilita una única
      solicitud de prueba: si responde bien vuelve a `CLOSED`; si falla reabre `OPEN`.
    """

    def __init__(
        self,
        nombre: str,
        umbral_fallos: int = 5,
        tiempo_reset_segundos: float = 30.0,
        reloj: Callable[[], float] = time.monotonic,
    ) -> None:
        self.nombre = nombre
        self.umbral_fallos = max(1, int(umbral_fallos))
        self.tiempo_reset_segundos = max(0.1, float(tiempo_reset_segundos))
        self._reloj = reloj
        self._lock = threading.Lock()
        self._estado = EstadoCircuito.CLOSED
        self._fallos_consecutivos = 0
        self._abierto_hasta = 0.0
        self._prueba_en_curso = False

    def _actualizar_estado_si_vencio(self) -> None:
        if self._estado == EstadoCircuito.OPEN and self._reloj() >= self._abierto_hasta:
            self._estado = EstadoCircuito.HALF_OPEN
            self._prueba_en_curso = False

    @property
    def estado(self) -> EstadoCircuito:
        with self._lock:
            self._actualizar_estado_si_vencio()
            return self._estado

    @property
    def fallos_consecutivos(self) -> int:
        with self._lock:
            return self._fallos_consecutivos

    def _segundos_restantes(self) -> int:
        restante = self._abierto_hasta - self._reloj()
        return max(1, math.ceil(restante))

    def permitir_solicitud(self) -> None:
        """Autoriza el paso de una solicitud o lanza 503 fail-fast si el circuito está abierto."""
        with self._lock:
            self._actualizar_estado_si_vencio()
            if self._estado == EstadoCircuito.OPEN:
                retry_after = self._segundos_restantes()
                llamadas_dependencias.add(
                    1, {"servicio": self.nombre, "resultado": "circuito_abierto"}
                )
                raise DependenciaNoDisponibleError(
                    servicio=self.nombre,
                    detail=f"Circuito abierto para '{self.nombre}': se omite la llamada para evitar bloqueos",
                    retry_after=retry_after,
                )
            if self._estado == EstadoCircuito.HALF_OPEN:
                if self._prueba_en_curso:
                    raise DependenciaNoDisponibleError(
                        servicio=self.nombre,
                        detail=f"Recuperación en verificación para '{self.nombre}'",
                        retry_after=1,
                    )
                self._prueba_en_curso = True

    def registrar_exito(self) -> None:
        """Cierra el circuito y reinicia el contador de fallos tras una respuesta válida."""
        with self._lock:
            estado_previo = self._estado
            self._estado = EstadoCircuito.CLOSED
            self._fallos_consecutivos = 0
            self._abierto_hasta = 0.0
            self._prueba_en_curso = False
            if estado_previo != EstadoCircuito.CLOSED:
                logger.info(
                    "CircuitBreaker '%s' recuperado (%s -> closed)",
                    self.nombre,
                    estado_previo.value,
                )

    def registrar_fallo(self) -> None:
        """Registra un fallo de disponibilidad y abre el circuito si se supera el umbral."""
        with self._lock:
            self._fallos_consecutivos += 1
            self._prueba_en_curso = False
            debe_abrir = (
                self._estado == EstadoCircuito.HALF_OPEN
                or self._fallos_consecutivos >= self.umbral_fallos
            )
            if debe_abrir:
                self._estado = EstadoCircuito.OPEN
                self._abierto_hasta = self._reloj() + self.tiempo_reset_segundos
                aperturas_circuit_breaker.add(1, {"servicio": self.nombre})
                logger.warning(
                    "CircuitBreaker '%s' ABIERTO tras %d fallo(s) consecutivo(s); reintento en %.1fs",
                    self.nombre,
                    self._fallos_consecutivos,
                    self.tiempo_reset_segundos,
                )

    def reiniciar(self) -> None:
        """Devuelve el circuito a estado inicial CLOSED."""
        with self._lock:
            self._estado = EstadoCircuito.CLOSED
            self._fallos_consecutivos = 0
            self._abierto_hasta = 0.0
            self._prueba_en_curso = False


class ClienteHttpResiliente:
    """
    Cliente HTTP síncrono con timeout configurable, reintentos limitados con backoff
    exponencial y Circuit Breaker.
    """

    def __init__(
        self,
        nombre: str,
        base_url: str,
        timeout_segundos: float = 2.0,
        max_reintentos: int = 3,
        backoff_base_segundos: float = 0.2,
        circuit_breaker: Optional[CircuitBreaker] = None,
        transport: Optional[httpx.BaseTransport] = None,
        esperar: Callable[[float], None] = time.sleep,
    ) -> None:
        self.nombre = nombre
        self.base_url = base_url.rstrip("/")
        self.timeout_segundos = max(0.05, float(timeout_segundos))
        self.max_reintentos = max(1, int(max_reintentos))
        self.backoff_base_segundos = max(0.0, float(backoff_base_segundos))
        self.circuit_breaker = circuit_breaker or CircuitBreaker(nombre=nombre)
        self._transport = transport
        self._esperar = esperar

    def _calcular_backoff(self, intento: int) -> float:
        return min(
            self.backoff_base_segundos * (2 ** (intento - 1)),
            BACKOFF_MAX_SEGUNDOS,
        )

    def solicitar(
        self,
        metodo: str,
        ruta: str,
        json_body: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        idempotency_key: Optional[str] = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> httpx.Response:
        """
        Ejecuta una solicitud HTTP aplicando Circuit Breaker, timeout y reintentos.

        - Respuestas 2xx y 4xx (excepto 429) no se reintentan ni abren el circuito.
        - Timeouts, errores de red y respuestas 429/5xx se reintentan hasta `max_reintentos`.
        - Si todos los intentos fallan, registra el fallo en el Circuit Breaker y lanza
          `DependenciaNoDisponibleError` (HTTP 503 RFC 9457 con `Retry-After`).
        """
        self.circuit_breaker.permitir_solicitud()

        req_headers: Dict[str, str] = {"Accept": "application/json"}
        req_headers.update(obtener_headers_correlacion())
        if headers:
            req_headers.update(headers)
        if idempotency_key:
            req_headers["Idempotency-Key"] = idempotency_key

        url = f"{self.base_url}/{ruta.lstrip('/')}"
        timeout = httpx.Timeout(self.timeout_segundos)
        ultimo_motivo = "Error de comunicación"

        with httpx.Client(transport=self._transport, timeout=timeout) as client:
            for intento in range(1, self.max_reintentos + 1):
                try:
                    respuesta = client.request(
                        metodo, url, json=json_body, headers=req_headers, params=params
                    )
                except httpx.TimeoutException:
                    ultimo_motivo = (
                        f"Timeout ({self.timeout_segundos}s) consultando '{self.nombre}'"
                    )
                    logger.warning(
                        "[%s] %s %s -> timeout (intento %d/%d)",
                        self.nombre,
                        metodo,
                        ruta,
                        intento,
                        self.max_reintentos,
                    )
                except httpx.HTTPError as exc:
                    ultimo_motivo = (
                        f"Error de red consultando '{self.nombre}': {type(exc).__name__}"
                    )
                    logger.warning(
                        "[%s] %s %s -> error de transporte %s (intento %d/%d)",
                        self.nombre,
                        metodo,
                        ruta,
                        type(exc).__name__,
                        intento,
                        self.max_reintentos,
                    )
                else:
                    if respuesta.status_code not in ESTADOS_HTTP_REINTENTABLES:
                        self.circuit_breaker.registrar_exito()
                        resultado = "ok" if respuesta.status_code < 400 else "error_cliente"
                        llamadas_dependencias.add(
                            1, {"servicio": self.nombre, "resultado": resultado}
                        )
                        return respuesta

                    ultimo_motivo = (
                        f"'{self.nombre}' respondió HTTP {respuesta.status_code}"
                    )
                    logger.warning(
                        "[%s] %s %s -> HTTP %d (intento %d/%d)",
                        self.nombre,
                        metodo,
                        ruta,
                        respuesta.status_code,
                        intento,
                        self.max_reintentos,
                    )

                if intento < self.max_reintentos:
                    reintentos_dependencias.add(1, {"servicio": self.nombre})
                    demora = self._calcular_backoff(intento)
                    if demora > 0:
                        self._esperar(demora)

        self.circuit_breaker.registrar_fallo()
        llamadas_dependencias.add(1, {"servicio": self.nombre, "resultado": "fallo"})
        retry_after = (
            max(1, math.ceil(self.circuit_breaker.tiempo_reset_segundos))
            if self.circuit_breaker.estado == EstadoCircuito.OPEN
            else 5
        )
        raise DependenciaNoDisponibleError(
            servicio=self.nombre,
            detail=f"{ultimo_motivo} tras {self.max_reintentos} intento(s)",
            retry_after=retry_after,
        )
