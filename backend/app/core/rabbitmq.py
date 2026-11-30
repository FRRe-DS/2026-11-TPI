from datetime import datetime, timezone
import json
import logging
from typing import Any, Callable, Dict, List, Optional
import uuid

import pika
from pika.exceptions import AMQPError

from app.core.config import settings

logger = logging.getLogger("m7.rabbitmq")

# Hook para capturar eventos en tests sin necesidad de un broker real
_test_event_listener: Optional[Callable[[str, Dict[str, Any]], None]] = None
_eventos_publicados_en_memoria: List[Dict[str, Any]] = []


def establecer_listener_test(
    listener: Optional[Callable[[str, Dict[str, Any]], None]]
) -> None:
    """Permite inyectar un callback de prueba para interceptar eventos emitidos."""
    global _test_event_listener
    _test_event_listener = listener


def obtener_eventos_en_memoria() -> List[Dict[str, Any]]:
    """Retorna la lista de eventos publicados durante las pruebas."""
    return list(_eventos_publicados_en_memoria)


def limpiar_eventos_en_memoria() -> None:
    """Limpia el buffer de eventos capturados para testing."""
    _eventos_publicados_en_memoria.clear()


def crear_envelope(
    event_type: str,
    data: Dict[str, Any],
    correlation_id: Optional[str] = None,
    idempotency_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Construye la envoltura estándar de evento definida en docs/catalogo-eventos.md (RNF-03.1)."""
    ahora_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "event_id": str(uuid.uuid4()),
        "event_type": event_type,
        "event_version": "1.0",
        "occurred_at": ahora_utc,
        "source": "m7-tarifas-pagos-liquidaciones",
        "correlation_id": correlation_id or str(uuid.uuid4()),
        "idempotency_key": idempotency_key or "",
        "data": data,
    }


def verificar_rabbitmq_salud() -> bool:
    """Comprueba conectividad con RabbitMQ con timeout corto para healthcheck. No arroja excepciones."""
    if not settings.RABBITMQ_ENABLED:
        return False
    try:
        credentials = pika.PlainCredentials(
            settings.RABBITMQ_USER, settings.RABBITMQ_PASSWORD
        )
        params = pika.ConnectionParameters(
            host=settings.RABBITMQ_HOST,
            port=settings.RABBITMQ_PORT,
            virtual_host=settings.RABBITMQ_VHOST,
            credentials=credentials,
            socket_timeout=1.5,
            blocked_connection_timeout=1.5,
        )
        connection = pika.BlockingConnection(params)
        if connection.is_open:
            connection.close()
            return True
        return False
    except (AMQPError, Exception) as exc:
        logger.debug("RabbitMQ no responde al healthcheck: %s", exc)
        return False


def publicar_evento(
    event_type: str,
    data: Dict[str, Any],
    correlation_id: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    routing_key: Optional[str] = None,
) -> bool:
    """Publica un evento asíncrono en RabbitMQ siguiendo el catálogo común (RNF-10 / RNF-03.1).

    Garantiza degradación elegante: si el broker está caído o deshabilitado, registra
    el incidente sin interrumpir el flujo transaccional HTTP del microservicio.
    """
    envelope = crear_envelope(
        event_type=event_type,
        data=data,
        correlation_id=correlation_id,
        idempotency_key=idempotency_key,
    )
    clave_enrutamiento = routing_key or f"m7.{event_type}"

    # Soporte para interceptor de tests
    _eventos_publicados_en_memoria.append(envelope)
    if _test_event_listener is not None:
        try:
            _test_event_listener(clave_enrutamiento, envelope)
        except Exception as exc:
            logger.warning("Error en listener de prueba de eventos: %s", exc)

    if not settings.RABBITMQ_ENABLED:
        logger.debug(
            "RabbitMQ deshabilitado por configuración. Evento '%s' no enviado a broker.",
            event_type,
        )
        return True

    connection = None
    try:
        credentials = pika.PlainCredentials(
            settings.RABBITMQ_USER, settings.RABBITMQ_PASSWORD
        )
        params = pika.ConnectionParameters(
            host=settings.RABBITMQ_HOST,
            port=settings.RABBITMQ_PORT,
            virtual_host=settings.RABBITMQ_VHOST,
            credentials=credentials,
            socket_timeout=2.0,
            blocked_connection_timeout=2.0,
        )
        connection = pika.BlockingConnection(params)
        channel = connection.channel()

        channel.exchange_declare(
            exchange=settings.RABBITMQ_EXCHANGE,
            exchange_type="topic",
            durable=True,
        )

        cuerpo_mensaje = json.dumps(envelope, default=str)
        channel.basic_publish(
            exchange=settings.RABBITMQ_EXCHANGE,
            routing_key=clave_enrutamiento,
            body=cuerpo_mensaje,
            properties=pika.BasicProperties(
                content_type="application/json",
                delivery_mode=2,  # Mensaje persistente
                headers={"X-Request-Id": envelope["correlation_id"]},
            ),
        )
        logger.info(
            "Evento '%s' publicado en exchange '%s' con routing_key '%s' [event_id=%s].",
            event_type,
            settings.RABBITMQ_EXCHANGE,
            clave_enrutamiento,
            envelope["event_id"],
        )
        return True
    except (AMQPError, Exception) as exc:
        logger.error(
            "Fallo al publicar evento asíncrono '%s' en RabbitMQ (%s:%s): %s. "
            "Se preserva la transacción financiera local.",
            event_type,
            settings.RABBITMQ_HOST,
            settings.RABBITMQ_PORT,
            exc,
        )
        return False
    finally:
        if connection and connection.is_open:
            try:
                connection.close()
            except Exception:
                pass
