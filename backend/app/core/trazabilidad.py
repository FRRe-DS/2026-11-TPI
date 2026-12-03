"""
Trazabilidad distribuida, logs estructurados en JSON y correlación (RNF-14).

Capacidades:
- Contexto de correlación por solicitud con `contextvars` (`correlation_id`,
  `request_id`, `viaje_id`, `reserva_id`).
- Formateo de logs en JSON estructurado listo para Loki/Grafana, incluyendo
  `trace_id` y `span_id` del span activo de OpenTelemetry.
- Inyección de atributos de correlación en el span activo de OpenTelemetry
  (`correlation.id`, `request.id`, `viaje.id`, `reserva.id`).
- Helpers reutilizables (`obtener_headers_correlacion`) para propagar la
  correlación en llamadas HTTP salientes (RNF-13) y mensajería (RNF-10).
- Sanitización básica de campos sensibles en metadatos de logs (RNF-19).
"""
from contextvars import ContextVar, Token
from datetime import datetime, timezone
import json
import logging
import os
import re
from typing import Any, Dict, Optional
import uuid

from opentelemetry import trace

CORRELATION_ID_REGEX = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
MARCADOR_REDACCION = "***"

# Patrones para redactar secretos o datos financieros en mensajes de texto libre (RNF-19)
JWT_REGEX = re.compile(
    r"(?<![A-Za-z0-9-])eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)?"
)
TARJETA_REGEX = re.compile(
    r"(?<![A-Za-z0-9-])\d(?:[ -]?\d){12,18}(?![A-Za-z0-9-])"
)
# Credenciales de Mercado Pago (access token / public key): `TEST-...` o `APP_USR-...`
MERCADOPAGO_CREDENCIAL_REGEX = re.compile(
    r"(?<![A-Za-z0-9_-])(?:TEST|APP_USR)-[A-Za-z0-9-]{8,}"
)

CLAVES_SENSIBLES = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "token",
        "token_pasarela",
        "access_token",
        "refresh_token",
        "authorization",
        "api_key",
        "x-webhook-secret",
        "x_webhook_secret",
        "webhook_secret",
        "webhook_pasarela_secret",
        "mp_access_token",
        "mp_webhook_secret",
        "x-signature",
        "x_signature",
        "card_number",
        "numero_tarjeta",
        "cvv",
        "cvc",
        "pan",
        "cbu",
        "cvu",
        "dni",
    }
)

CAMPOS_RESERVADOS_LOGRECORD = frozenset(
    {
        "name",
        "msg",
        "args",
        "levelname",
        "levelno",
        "pathname",
        "filename",
        "module",
        "exc_info",
        "exc_text",
        "stack_info",
        "lineno",
        "funcName",
        "created",
        "msecs",
        "relativeCreated",
        "thread",
        "threadName",
        "processName",
        "process",
        "message",
        "asctime",
        "taskName",
        "correlation_id",
        "request_id",
        "viaje_id",
        "reserva_id",
        "trace_id",
        "span_id",
    }
)

_contexto_var: ContextVar[Optional[Dict[str, Optional[str]]]] = ContextVar(
    "m7_contexto_correlacion", default=None
)


def normalizar_identificador(valor: Optional[str]) -> Optional[str]:
    """Devuelve el identificador limpio si cumple el formato seguro; si no, None."""
    if not valor:
        return None
    limpio = valor.strip()
    if CORRELATION_ID_REGEX.match(limpio):
        return limpio
    return None


def normalizar_o_generar_correlation_id(
    valor: Optional[str], fallback: Optional[str] = None
) -> str:
    """Normaliza `X-Correlation-ID`, usa `fallback` si es válido o genera un UUIDv4."""
    normalizado = normalizar_identificador(valor)
    if normalizado:
        return normalizado
    fallback_normalizado = normalizar_identificador(fallback)
    if fallback_normalizado:
        return fallback_normalizado
    return str(uuid.uuid4())


def _inyectar_en_span_actual(
    correlation_id: Optional[str] = None,
    request_id: Optional[str] = None,
    viaje_id: Optional[str] = None,
    reserva_id: Optional[str] = None,
) -> None:
    """Agrega atributos de correlación al span activo de OpenTelemetry si está grabando."""
    span = trace.get_current_span()
    if span is None or not span.is_recording():
        return
    if correlation_id:
        span.set_attribute("correlation.id", correlation_id)
    if request_id:
        span.set_attribute("request.id", request_id)
    if viaje_id:
        span.set_attribute("viaje.id", viaje_id)
    if reserva_id:
        span.set_attribute("reserva.id", reserva_id)


def _obtener_ids_traza_otel() -> Dict[str, Optional[str]]:
    """Extrae `trace_id` y `span_id` en hexadecimal del span activo de OpenTelemetry."""
    span = trace.get_current_span()
    if span is None:
        return {"trace_id": None, "span_id": None}
    ctx = span.get_span_context()
    if ctx is None or not ctx.is_valid:
        return {"trace_id": None, "span_id": None}
    return {
        "trace_id": f"{ctx.trace_id:032x}",
        "span_id": f"{ctx.span_id:016x}",
    }


def establecer_contexto_correlacion(
    correlation_id: str,
    request_id: Optional[str] = None,
    viaje_id: Optional[str] = None,
    reserva_id: Optional[str] = None,
) -> Token:
    """Inicializa un contexto aislado por solicitud y actualiza el span de OpenTelemetry."""
    corr = normalizar_o_generar_correlation_id(correlation_id)
    req = normalizar_identificador(request_id) or corr
    viaje = normalizar_identificador(viaje_id)
    reserva = normalizar_identificador(reserva_id)

    contexto: Dict[str, Optional[str]] = {
        "correlation_id": corr,
        "request_id": req,
        "viaje_id": viaje,
        "reserva_id": reserva,
    }
    token = _contexto_var.set(contexto)
    _inyectar_en_span_actual(
        correlation_id=corr,
        request_id=req,
        viaje_id=viaje,
        reserva_id=reserva,
    )
    return token


def limpiar_contexto_correlacion(token: Token) -> None:
    """Restaura la `ContextVar` al finalizar la solicitud."""
    _contexto_var.reset(token)


def registrar_entidades_correlacion(
    viaje_id: Optional[str] = None,
    reserva_id: Optional[str] = None,
) -> None:
    """Asocia `viaje_id` y/o `reserva_id` al contexto activo y al span de OpenTelemetry."""
    viaje = normalizar_identificador(viaje_id)
    reserva = normalizar_identificador(reserva_id)
    contexto = _contexto_var.get()
    if contexto is not None:
        if viaje:
            contexto["viaje_id"] = viaje
        if reserva:
            contexto["reserva_id"] = reserva
    _inyectar_en_span_actual(viaje_id=viaje, reserva_id=reserva)


def obtener_contexto_correlacion() -> Dict[str, Optional[str]]:
    """Devuelve el contexto completo de correlación y los IDs de traza OpenTelemetry."""
    contexto = _contexto_var.get() or {}
    traza = _obtener_ids_traza_otel()
    return {
        "correlation_id": contexto.get("correlation_id"),
        "request_id": contexto.get("request_id"),
        "viaje_id": contexto.get("viaje_id"),
        "reserva_id": contexto.get("reserva_id"),
        "trace_id": traza["trace_id"],
        "span_id": traza["span_id"],
    }


def obtener_headers_correlacion() -> Dict[str, str]:
    """Construye los headers de correlación para propagar en llamadas HTTP o eventos."""
    contexto = _contexto_var.get() or {}
    headers: Dict[str, str] = {}
    if contexto.get("correlation_id"):
        headers["X-Correlation-ID"] = contexto["correlation_id"]
    if contexto.get("request_id"):
        headers["X-Request-Id"] = contexto["request_id"]
    if contexto.get("viaje_id"):
        headers["X-Viaje-Id"] = contexto["viaje_id"]
    if contexto.get("reserva_id"):
        headers["X-Reserva-Id"] = contexto["reserva_id"]
    return headers


def redactar_texto_sensible(texto: str) -> str:
    """Redacta posibles JWT (`eyJ...`) y números de tarjeta (13-19 dígitos) en texto libre."""
    if not texto:
        return texto
    redactado = JWT_REGEX.sub(MARCADOR_REDACCION, texto)
    redactado = TARJETA_REGEX.sub(MARCADOR_REDACCION, redactado)
    redactado = MERCADOPAGO_CREDENCIAL_REGEX.sub(MARCADOR_REDACCION, redactado)
    return redactado


def sanitizar_datos(valor: Any, clave: Optional[str] = None) -> Any:
    """Oculta valores asociados a claves sensibles y redacta patrones en texto libre."""
    if clave and clave.strip().lower() in CLAVES_SENSIBLES:
        return MARCADOR_REDACCION
    if isinstance(valor, dict):
        return {k: sanitizar_datos(v, clave=str(k)) for k, v in valor.items()}
    if isinstance(valor, list):
        return [sanitizar_datos(item) for item in valor]
    if isinstance(valor, tuple):
        return tuple(sanitizar_datos(item) for item in valor)
    if isinstance(valor, str):
        return redactar_texto_sensible(valor)
    return valor


class FiltroCorrelacion(logging.Filter):
    """Inyecta campos de correlación y OpenTelemetry en cada `LogRecord`."""

    def filter(self, record: logging.LogRecord) -> bool:
        ctx = obtener_contexto_correlacion()
        record.correlation_id = ctx["correlation_id"]
        record.request_id = ctx["request_id"]
        record.viaje_id = ctx["viaje_id"]
        record.reserva_id = ctx["reserva_id"]
        record.trace_id = ctx["trace_id"]
        record.span_id = ctx["span_id"]
        return True


class JsonLogFormatter(logging.Formatter):
    """Formateador de logs en JSON estructurado (una línea por evento) para Loki/Grafana."""

    def __init__(self, service_name: Optional[str] = None) -> None:
        super().__init__()
        self.service_name = service_name or os.getenv("OTEL_SERVICE_NAME", "m7-pagos")

    def format(self, record: logging.LogRecord) -> str:
        payload: Dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(
                record.created, tz=timezone.utc
            ).isoformat(),
            "level": record.levelname,
            "service": self.service_name,
            "logger": record.name,
            "message": redactar_texto_sensible(record.getMessage()),
        }

        for campo in (
            "correlation_id",
            "request_id",
            "viaje_id",
            "reserva_id",
            "trace_id",
            "span_id",
        ):
            valor = getattr(record, campo, None)
            if valor is not None:
                payload[campo] = valor

        for clave, valor in record.__dict__.items():
            if clave in CAMPOS_RESERVADOS_LOGRECORD or clave.startswith("_"):
                continue
            payload[clave] = sanitizar_datos(valor, clave=clave)

        if record.exc_info:
            payload["exception"] = redactar_texto_sensible(
                self.formatException(record.exc_info)
            )

        return json.dumps(payload, ensure_ascii=False, default=str)


def configurar_logging_json(nivel: int = logging.INFO) -> None:
    """Configura el logging raíz en formato JSON estructurado con filtro de correlación."""
    root_logger = logging.getLogger()
    root_logger.setLevel(nivel)

    filtro = FiltroCorrelacion()
    formatter = JsonLogFormatter()

    ya_configurado = False
    for handler in root_logger.handlers:
        if getattr(handler, "_m7_json_handler", False):
            ya_configurado = True
        if not any(isinstance(f, FiltroCorrelacion) for f in handler.filters):
            handler.addFilter(filtro)

    if not ya_configurado:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        stream_handler.addFilter(filtro)
        setattr(stream_handler, "_m7_json_handler", True)
        root_logger.addHandler(stream_handler)
