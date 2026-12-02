from datetime import datetime, timezone
import json
import logging
from typing import Any, Callable, Dict, List, Optional
import uuid

import pika
from pika.exceptions import AMQPError

from app.core.config import settings

logger = logging.getLogger("m7.rabbitmq")

APP_ID_M7 = "m7-tarifas-pagos-liquidaciones"

# Contrato oficial de eventos M8 (EventoEntrada en camelCase hacia movilidad.eventos)
ROUTING_KEYS_M8: Dict[str, str] = {
    "PAGO_CAPTURADO": "pago.capturado",
    "REINTEGRO_REGISTRADO": "reintegro.registrado",
    "PAGO_FALLIDO": "pago.fallido",
    "LIQUIDACION_TRANSFERIDA": "liquidacion.transferida",
}

CLAVES_PERMITIDAS_EVENTO_M8 = frozenset(
    {
        "eventoId",
        "tipo",
        "origen",
        "ocurridoEn",
        "viajeId",
        "reservaId",
        "pagoId",
        "destinatarios",
        "detalle",
    }
)
CLAVES_PERMITIDAS_DESTINATARIO_M8 = frozenset(
    {"usuarioId", "rol", "email", "telefono", "canalesPreferidos"}
)
CLAVES_PERMITIDAS_DETALLE_M8 = frozenset(
    {
        "origen",
        "destino",
        "fechaProgramada",
        "zonaHoraria",
        "tipoVehiculo",
        "motivo",
        "importe",
    }
)
CLAVES_PERMITIDAS_IMPORTE_M8 = frozenset({"monto", "moneda"})
ROLES_DESTINATARIO_M8 = frozenset({"CLIENTE", "CONDUCTOR"})
CANALES_DESTINATARIO_M8 = frozenset({"EMAIL", "SMS", "PUSH"})

# Hook para capturar eventos en tests sin necesidad de un broker real
_test_event_listener: Optional[Callable[[str, Dict[str, Any]], None]] = None
_eventos_publicados_en_memoria: List[Dict[str, Any]] = []

_test_m8_event_listener: Optional[Callable[[str, Dict[str, Any]], None]] = None
_eventos_m8_en_memoria: List[Dict[str, Any]] = []


def establecer_listener_test(
    listener: Optional[Callable[[str, Dict[str, Any]], None]]
) -> None:
    """Permite inyectar un callback de prueba para interceptar eventos emitidos."""
    global _test_event_listener
    _test_event_listener = listener


def establecer_listener_m8_test(
    listener: Optional[Callable[[str, Dict[str, Any]], None]]
) -> None:
    """Permite inyectar un callback de prueba para interceptar eventos EventoEntrada hacia M8."""
    global _test_m8_event_listener
    _test_m8_event_listener = listener


def obtener_eventos_en_memoria() -> List[Dict[str, Any]]:
    """Retorna la lista de eventos publicados en el exchange interno durante las pruebas."""
    return list(_eventos_publicados_en_memoria)


def obtener_eventos_m8_en_memoria() -> List[Dict[str, Any]]:
    """Retorna la lista de publicaciones EventoEntrada hacia M8 capturadas en memoria."""
    return list(_eventos_m8_en_memoria)


def limpiar_eventos_m8_en_memoria() -> None:
    """Limpia el buffer de eventos M8 capturados para testing."""
    _eventos_m8_en_memoria.clear()


def limpiar_eventos_en_memoria() -> None:
    """Limpia ambos buffers de eventos capturados para testing (interno y M8)."""
    _eventos_publicados_en_memoria.clear()
    _eventos_m8_en_memoria.clear()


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


def _normalizar_uuid_m8(valor: str, campo: str) -> str:
    """Valida y normaliza un UUID en formato canónico para el contrato EventoEntrada de M8."""
    try:
        return str(uuid.UUID(str(valor)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError(f"El campo '{campo}' debe ser un UUID válido.") from exc


def crear_evento_m8(
    tipo: str,
    destinatarios: List[Dict[str, Any]],
    pago_id: Optional[str] = None,
    viaje_id: Optional[str] = None,
    reserva_id: Optional[str] = None,
    monto: Optional[float] = None,
    moneda: str = "ARS",
    motivo: Optional[str] = None,
    tipo_vehiculo: Optional[str] = None,
    evento_id: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    ocurrido_en: Optional[str] = None,
) -> Dict[str, Any]:
    """Construye un mensaje exacto `EventoEntrada` en camelCase según el contrato oficial de M8.

    Garantiza `additionalProperties: false` en todos los niveles (raíz, `destinatarios`,
    `detalle` e `importe`) y omite campos opcionales `None` (ej. `reservaId` sin `viajeId`).
    """
    tipo_norm = (tipo or "").strip().upper()
    if tipo_norm not in ROUTING_KEYS_M8:
        raise ValueError(
            f"Tipo de evento M8 no soportado: '{tipo}'. Permitidos: {sorted(ROUTING_KEYS_M8)}."
        )

    if not (viaje_id or reserva_id or pago_id):
        raise ValueError(
            "EventoEntrada requiere al menos uno de: viajeId, reservaId o pagoId."
        )

    if not destinatarios or not (1 <= len(destinatarios) <= 5):
        raise ValueError("EventoEntrada requiere entre 1 y 5 destinatarios.")

    destinatarios_limpios: List[Dict[str, Any]] = []
    for dest in destinatarios:
        if not isinstance(dest, dict):
            raise ValueError("Cada destinatario debe ser un diccionario.")
        desconocidos = set(dest.keys()) - CLAVES_PERMITIDAS_DESTINATARIO_M8
        if desconocidos:
            raise ValueError(
                f"Campos desconocidos en Destinatario M8: {sorted(desconocidos)}."
            )
        usuario_id = _normalizar_uuid_m8(dest.get("usuarioId", ""), "usuarioId")
        rol = str(dest.get("rol", "")).strip().upper()
        if rol not in ROLES_DESTINATARIO_M8:
            raise ValueError(f"Rol de destinatario inválido para M8: '{rol}'.")

        item: Dict[str, Any] = {
            "usuarioId": usuario_id,
            "rol": rol,
        }
        if dest.get("email"):
            item["email"] = str(dest["email"]).strip()
        if dest.get("telefono"):
            item["telefono"] = str(dest["telefono"]).strip()
        if dest.get("canalesPreferidos"):
            canales: List[str] = []
            for canal in dest["canalesPreferidos"]:
                canal_norm = str(canal).strip().upper()
                if canal_norm not in CANALES_DESTINATARIO_M8:
                    raise ValueError(f"Canal inválido para M8: '{canal}'.")
                if canal_norm not in canales:
                    canales.append(canal_norm)
            if canales:
                item["canalesPreferidos"] = canales
        destinatarios_limpios.append(item)

    if evento_id is not None:
        evento_id_final = _normalizar_uuid_m8(evento_id, "eventoId")
    elif idempotency_key:
        evento_id_final = str(
            uuid.uuid5(uuid.NAMESPACE_URL, f"m7:m8:{tipo_norm}:{idempotency_key}")
        )
    else:
        evento_id_final = str(uuid.uuid4())

    ocurrido_en_final = (
        ocurrido_en or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    )

    evento: Dict[str, Any] = {
        "eventoId": evento_id_final,
        "tipo": tipo_norm,
        "origen": "M7",
        "ocurridoEn": ocurrido_en_final,
    }
    if viaje_id:
        evento["viajeId"] = _normalizar_uuid_m8(viaje_id, "viajeId")
    if reserva_id:
        evento["reservaId"] = _normalizar_uuid_m8(reserva_id, "reservaId")
    if pago_id:
        evento["pagoId"] = _normalizar_uuid_m8(pago_id, "pagoId")

    evento["destinatarios"] = destinatarios_limpios

    detalle: Dict[str, Any] = {}
    if tipo_vehiculo:
        tv_norm = str(tipo_vehiculo).strip().upper()
        if tv_norm not in ("AUTO", "MOTO"):
            raise ValueError(f"tipoVehiculo inválido para M8: '{tipo_vehiculo}'.")
        detalle["tipoVehiculo"] = tv_norm
    if motivo and str(motivo).strip():
        detalle["motivo"] = str(motivo).strip()[:500]
    if monto is not None:
        moneda_norm = (moneda or "ARS").strip().upper()
        if len(moneda_norm) != 3 or not moneda_norm.isalpha():
            raise ValueError(f"Moneda ISO 4217 inválida para M8: '{moneda}'.")
        detalle["importe"] = {
            "monto": round(max(0.0, float(monto)), 2),
            "moneda": moneda_norm,
        }

    if detalle:
        evento["detalle"] = detalle

    return evento


def publicar_evento_m8(
    tipo: str,
    destinatarios: List[Dict[str, Any]],
    pago_id: Optional[str] = None,
    viaje_id: Optional[str] = None,
    reserva_id: Optional[str] = None,
    monto: Optional[float] = None,
    moneda: str = "ARS",
    motivo: Optional[str] = None,
    tipo_vehiculo: Optional[str] = None,
    evento_id: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    correlation_id: Optional[str] = None,
    ocurrido_en: Optional[str] = None,
) -> bool:
    """Publica un evento en formato `EventoEntrada` hacia el exchange `movilidad.eventos` de M8.

    Mantiene degradación elegante: ante fallos del broker o datos inválidos registra el
    incidente sin revertir la transacción financiera ya confirmada en M7.
    """
    try:
        evento = crear_evento_m8(
            tipo=tipo,
            destinatarios=destinatarios,
            pago_id=pago_id,
            viaje_id=viaje_id,
            reserva_id=reserva_id,
            monto=monto,
            moneda=moneda,
            motivo=motivo,
            tipo_vehiculo=tipo_vehiculo,
            evento_id=evento_id,
            idempotency_key=idempotency_key,
            ocurrido_en=ocurrido_en,
        )
    except ValueError as exc:
        logger.error(
            "EventoEntrada M8 descartado por error de contrato (%s): %s", tipo, exc
        )
        return False

    routing_key = ROUTING_KEYS_M8[evento["tipo"]]
    exchange = settings.RABBITMQ_M8_EXCHANGE
    app_id = settings.RABBITMQ_M8_APP_ID or APP_ID_M7
    headers_amqp = {"X-Request-Id": correlation_id} if correlation_id else None

    registro_memoria: Dict[str, Any] = {
        "exchange": exchange,
        "routing_key": routing_key,
        "app_id": app_id,
        "content_type": "application/json",
        "delivery_mode": 2,
        "message_id": evento["eventoId"],
        "headers": dict(headers_amqp) if headers_amqp else {},
        "body": evento,
    }
    _eventos_m8_en_memoria.append(registro_memoria)
    if _test_m8_event_listener is not None:
        try:
            _test_m8_event_listener(routing_key, registro_memoria)
        except Exception as exc:
            logger.warning("Error en listener de prueba M8: %s", exc)

    if not settings.RABBITMQ_ENABLED:
        logger.debug(
            "RabbitMQ deshabilitado por configuración. Evento M8 '%s' (%s) no enviado a broker.",
            evento["tipo"],
            routing_key,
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
            exchange=exchange,
            exchange_type="topic",
            durable=True,
        )

        cuerpo_mensaje = json.dumps(evento, ensure_ascii=False, default=str)
        channel.basic_publish(
            exchange=exchange,
            routing_key=routing_key,
            body=cuerpo_mensaje,
            properties=pika.BasicProperties(
                content_type="application/json",
                delivery_mode=2,
                app_id=app_id,
                message_id=evento["eventoId"],
                headers=headers_amqp,
            ),
        )
        logger.info(
            "Evento M8 '%s' publicado en exchange '%s' con routing_key '%s' [eventoId=%s, app_id=%s].",
            evento["tipo"],
            exchange,
            routing_key,
            evento["eventoId"],
            app_id,
        )
        return True
    except (AMQPError, Exception) as exc:
        logger.error(
            "Fallo al publicar evento M8 '%s' en RabbitMQ (%s:%s): %s. "
            "Se preserva la transacción financiera local.",
            evento["tipo"],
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
