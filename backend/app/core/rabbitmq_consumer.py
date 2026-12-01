"""
Consumidor RabbitMQ adaptable para eventos de viajes (M6 / M9) — RNF-10 / Etapa 5.

Soporta de forma transparente ambos formatos acordados en el consorcio:
1. Catálogo común M7 (`docs/catalogo-eventos.md`):
   - `event_type`: `viaje.finalizado`, `viaje.cancelado`
   - `data`: `viaje_id`, `distancia_real_km`, `tiempo_real_min`, `tipo_vehiculo`, `aplica_cargo`, ...
2. Contrato M6 (`FRRe-DS/2026-TPI/contratos/m6_viajes/openapi.yml`):
   - `eventType`: `TripCompleted`, `TripCancelled`
   - `payload`: `tripId`, `vehicleType`, `closure.distanceKm`, `closure.durationSeconds`, ...

Garantías:
- Deduplicación idempotente por `event_id` persistida en `claves_idempotencia`.
- Propagación de `correlation_id` / `viaje_id` / `reserva_id` en logs JSON y spans OTel (RNF-14).
- Exchange, cola y routing keys configurables por variables de entorno (RNF-06).
"""
import json
import logging
from typing import Any, Dict, List, Optional
import uuid

import pika
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.contrato_utils import calcular_hash_cuerpo
from app.core.errors import ProblemaDominioError
from app.core.trazabilidad import (
    configurar_logging_json,
    establecer_contexto_correlacion,
    limpiar_contexto_correlacion,
)
from app.db.session import SessionLocal
from app.models.idempotencia import ClaveIdempotencia
from app.schemas.pagos import CargoCancelacionNuevoV1, PagoNuevoV1
from app.schemas.tarifas import TarifaFinalNuevaV1
from app.services import pagos_v1, tarifas_v1

logger = logging.getLogger("m7.rabbitmq.consumer")

EVENTOS_FINALIZACION = {"viaje.finalizado", "tripcompleted", "trip.completed"}
EVENTOS_CANCELACION = {"viaje.cancelado", "tripcancelled", "trip.cancelled"}

USUARIO_SISTEMA: Dict[str, Any] = {
    "sub": "m7-rabbitmq-consumer",
    "username": "m7-consumer",
    "scopes": [
        "tarifas:read",
        "tarifas:write",
        "pagos:read",
        "pagos:write",
        "OPERADOR",
    ],
    "payload": {"realm_access": {"roles": ["OPERADOR"]}},
}


def _normalizar_uuid_str(valor: Any) -> Optional[str]:
    if not valor:
        return None
    try:
        return str(uuid.UUID(str(valor).strip()))
    except (ValueError, AttributeError):
        return None


def normalizar_evento_m6(mensaje: Dict[str, Any]) -> Dict[str, Any]:
    """Traduce un mensaje de M6 o del catálogo M7 a una estructura canónica interna."""
    event_id = str(
        mensaje.get("event_id") or mensaje.get("eventId") or uuid.uuid4()
    ).strip()
    raw_type = str(
        mensaje.get("event_type") or mensaje.get("eventType") or ""
    ).strip()
    correlation_id = str(
        mensaje.get("correlation_id") or mensaje.get("correlationId") or event_id
    ).strip()

    cuerpo = mensaje.get("data")
    if not isinstance(cuerpo, dict):
        cuerpo = mensaje.get("payload")
    if not isinstance(cuerpo, dict):
        cuerpo = {}

    closure = cuerpo.get("closure") if isinstance(cuerpo.get("closure"), dict) else {}

    viaje_id = _normalizar_uuid_str(
        cuerpo.get("viaje_id") or cuerpo.get("tripId") or cuerpo.get("trip_id")
    )
    reserva_id = _normalizar_uuid_str(
        cuerpo.get("reserva_id") or cuerpo.get("reservationId") or cuerpo.get("reservation_id")
    )
    cliente_id = _normalizar_uuid_str(
        cuerpo.get("cliente_id") or cuerpo.get("clientId") or cuerpo.get("client_id")
    )
    beneficiario_id = _normalizar_uuid_str(
        cuerpo.get("beneficiario_id")
        or cuerpo.get("conductor_id")
        or cuerpo.get("driverId")
        or cuerpo.get("driver_id")
    )

    vehiculo_raw = str(
        cuerpo.get("tipo_vehiculo")
        or cuerpo.get("vehicleType")
        or cuerpo.get("vehicle_type")
        or "auto"
    ).strip().lower()
    tipo_vehiculo = vehiculo_raw if vehiculo_raw in ("auto", "moto") else "auto"

    distancia_raw = (
        cuerpo.get("distancia_real_km")
        if cuerpo.get("distancia_real_km") is not None
        else closure.get("distanceKm", cuerpo.get("distanceKm"))
    )
    distancia_km = float(distancia_raw) if distancia_raw is not None else 0.0

    # M6 informa closure.durationSeconds (en segundos); el catálogo M7 usa tiempo_real_min
    duracion_min: float
    if cuerpo.get("tiempo_real_min") is not None:
        duracion_min = float(cuerpo["tiempo_real_min"])
    elif cuerpo.get("duracion_real_min") is not None:
        duracion_min = float(cuerpo["duracion_real_min"])
    elif closure.get("durationSeconds") is not None:
        segundos = float(closure["durationSeconds"])
        duracion_min = round(segundos / 60.0, 2) if segundos > 0 else 0.0
    elif cuerpo.get("durationSeconds") is not None:
        segundos = float(cuerpo["durationSeconds"])
        duracion_min = round(segundos / 60.0, 2) if segundos > 0 else 0.0
    else:
        duracion_min = 0.0

    aplica_cargo = bool(
        cuerpo.get("aplica_cargo")
        if "aplica_cargo" in cuerpo
        else cuerpo.get("penaltyApplies", cuerpo.get("hasPenalty", False))
    )
    motivo = str(
        cuerpo.get("motivo") or cuerpo.get("reason") or "Cancelación de viaje"
    ).strip()
    metodo_raw = str(
        cuerpo.get("metodo") or cuerpo.get("paymentMethod") or ""
    ).strip().lower()
    metodo = (
        metodo_raw
        if metodo_raw in ("tarjeta", "efectivo", "billetera_virtual")
        else None
    )

    tipo_normalizado = raw_type.lower()
    if tipo_normalizado in EVENTOS_FINALIZACION:
        accion = "viaje.finalizado"
    elif tipo_normalizado in EVENTOS_CANCELACION:
        accion = "viaje.cancelado"
    else:
        accion = raw_type or "desconocido"

    return {
        "event_id": event_id,
        "event_type": accion,
        "correlation_id": correlation_id,
        "viaje_id": viaje_id,
        "reserva_id": reserva_id,
        "cliente_id": cliente_id,
        "beneficiario_id": beneficiario_id,
        "tipo_vehiculo": tipo_vehiculo,
        "distancia_km": distancia_km,
        "duracion_min": duracion_min,
        "aplica_cargo": aplica_cargo,
        "motivo": motivo,
        "metodo": metodo,
    }


def _registrar_deduplicacion(db: Session, event_id: str, evento: Dict[str, Any]) -> bool:
    """Devuelve True si el evento es nuevo y quedó reservado; False si ya fue procesado."""
    clave = f"ev:{event_id}"[:255]
    existente = db.scalar(
        select(ClaveIdempotencia).where(ClaveIdempotencia.clave == clave)
    )
    if existente is not None:
        return False

    registro = ClaveIdempotencia(
        clave=clave,
        endpoint="rabbitmq:m6",
        request_hash=calcular_hash_cuerpo(evento),
        estado="en_proceso",
    )
    db.add(registro)
    try:
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        return False


def _marcar_deduplicacion_completada(
    db: Session, event_id: str, resultado: Dict[str, Any]
) -> None:
    clave = f"ev:{event_id}"[:255]
    registro = db.scalar(
        select(ClaveIdempotencia).where(ClaveIdempotencia.clave == clave)
    )
    if registro is not None:
        registro.estado = "completada"
        registro.status_code = 200
        registro.respuesta_json = json.loads(json.dumps(resultado, default=str))
        db.commit()


def procesar_evento_m6(mensaje: Dict[str, Any], db: Session) -> Dict[str, Any]:
    """
    Procesa un evento recibido desde M6/M9 de forma idempotente y correlacionada.
    Retorna un diccionario con el estado del procesamiento (`procesado`, `duplicado`, `ignorado`).
    """
    evento = normalizar_evento_m6(mensaje)
    token = establecer_contexto_correlacion(
        correlation_id=evento["correlation_id"],
        request_id=evento["event_id"],
        viaje_id=evento["viaje_id"],
        reserva_id=evento["reserva_id"],
    )
    try:
        if evento["event_type"] not in ("viaje.finalizado", "viaje.cancelado"):
            logger.info("Evento ignorado por M7: '%s'", evento["event_type"])
            return {
                "status": "ignorado",
                "event_id": evento["event_id"],
                "event_type": evento["event_type"],
                "resultado": None,
            }

        if not _registrar_deduplicacion(db, evento["event_id"], evento):
            logger.info("Evento duplicado omitido [event_id=%s]", evento["event_id"])
            return {
                "status": "duplicado",
                "event_id": evento["event_id"],
                "event_type": evento["event_type"],
                "resultado": None,
            }

        resultado: Dict[str, Any] = {}

        if evento["event_type"] == "viaje.finalizado":
            viaje_id = evento["viaje_id"]
            if not viaje_id:
                resultado = {"accion": "omitido_sin_viaje_id"}
            else:
                datos_tf = TarifaFinalNuevaV1(
                    tipo_vehiculo=evento["tipo_vehiculo"],
                    distancia_real_km=evento["distancia_km"],
                    duracion_real_min=evento["duracion_min"],
                )
                try:
                    tarifa_final = tarifas_v1.calcular_tarifa_final_v1(
                        viaje_id=viaje_id, datos=datos_tf, db=db
                    )
                except ProblemaDominioError as exc:
                    if exc.status == 409:
                        tarifa_final = tarifas_v1.obtener_tarifa_final_v1(viaje_id, db)
                    else:
                        raise
                resultado["tarifa_final"] = tarifa_final

                # Contrato v1.1.0: `metodo` es opcional; si M6 no manda paymentMethod,
                # M7 usa el medio predeterminado del cliente o efectivo.
                if evento["cliente_id"] and evento["beneficiario_id"]:
                    total = float(tarifa_final["desglose"]["total"])
                    datos_pago = PagoNuevoV1(
                        viaje_id=uuid.UUID(viaje_id),
                        cliente_id=uuid.UUID(evento["cliente_id"]),
                        beneficiario_id=uuid.UUID(evento["beneficiario_id"]),
                        monto=total,
                        metodo=evento["metodo"],
                    )
                    pago_res = pagos_v1.crear_pago_v1(
                        datos=datos_pago,
                        idempotency_key=f"ev-pago-{evento['event_id']}",
                        usuario=USUARIO_SISTEMA,
                        db=db,
                    )
                    resultado["pago_registrado"] = True if pago_res else False

        elif evento["event_type"] == "viaje.cancelado":
            if not evento["aplica_cargo"]:
                resultado = {"accion": "sin_cargo"}
            elif evento["cliente_id"] and (evento["viaje_id"] or evento["reserva_id"]):
                metodo_cargo = (
                    evento["metodo"]
                    if evento["metodo"] in ("tarjeta", "billetera_virtual")
                    else None
                )
                datos_cargo = CargoCancelacionNuevoV1(
                    viaje_id=uuid.UUID(evento["viaje_id"]) if evento["viaje_id"] else None,
                    reserva_id=(
                        uuid.UUID(evento["reserva_id"]) if evento["reserva_id"] else None
                    ),
                    cliente_id=uuid.UUID(evento["cliente_id"]),
                    tipo_vehiculo=evento["tipo_vehiculo"],
                    metodo=metodo_cargo,
                    motivo=evento["motivo"],
                )
                cargo_res = pagos_v1.registrar_cargo_cancelacion_v1(
                    datos=datos_cargo,
                    idempotency_key=f"ev-cargo-{evento['event_id']}",
                    usuario=USUARIO_SISTEMA,
                    db=db,
                )
                resultado = {
                    "accion": "cargo_registrado",
                    "cargo": cargo_res if isinstance(cargo_res, dict) else None,
                }
            else:
                resultado = {"accion": "omitido_datos_incompletos"}

        _marcar_deduplicacion_completada(db, evento["event_id"], resultado)
        logger.info(
            "Evento '%s' procesado [event_id=%s]",
            evento["event_type"],
            evento["event_id"],
        )
        return {
            "status": "procesado",
            "event_id": evento["event_id"],
            "event_type": evento["event_type"],
            "resultado": resultado,
        }
    finally:
        limpiar_contexto_correlacion(token)


def obtener_routing_keys_configuradas() -> List[str]:
    """Devuelve la lista de routing keys de suscripción configuradas por entorno."""
    return [
        rk.strip()
        for rk in settings.RABBITMQ_M6_ROUTING_KEYS.split(",")
        if rk.strip()
    ]


def iniciar_consumidor_m6() -> None:
    """Inicia el worker bloqueante que escucha eventos de M6 en RabbitMQ con reconexión."""
    import time

    configurar_logging_json(logging.INFO)
    credentials = pika.PlainCredentials(
        settings.RABBITMQ_USER, settings.RABBITMQ_PASSWORD
    )
    params = pika.ConnectionParameters(
        host=settings.RABBITMQ_HOST,
        port=settings.RABBITMQ_PORT,
        virtual_host=settings.RABBITMQ_VHOST,
        credentials=credentials,
        heartbeat=60,
    )

    while True:
        connection = None
        try:
            connection = pika.BlockingConnection(params)
            channel = connection.channel()

            channel.exchange_declare(
                exchange=settings.RABBITMQ_M6_EXCHANGE,
                exchange_type="topic",
                durable=True,
            )
            channel.queue_declare(queue=settings.RABBITMQ_M6_QUEUE, durable=True)
            for rk in obtener_routing_keys_configuradas():
                channel.queue_bind(
                    exchange=settings.RABBITMQ_M6_EXCHANGE,
                    queue=settings.RABBITMQ_M6_QUEUE,
                    routing_key=rk,
                )

            channel.basic_qos(prefetch_count=1)

            def _on_message(ch, method, _properties, body: bytes) -> None:
                try:
                    mensaje = json.loads(body.decode("utf-8"))
                    if not isinstance(mensaje, dict):
                        raise ValueError("El cuerpo del evento debe ser un objeto JSON")
                except Exception as exc:
                    logger.error("Mensaje RabbitMQ malformado descartado: %s", exc)
                    ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
                    return

                with SessionLocal() as db:
                    try:
                        procesar_evento_m6(mensaje, db)
                        ch.basic_ack(delivery_tag=method.delivery_tag)
                    except Exception as exc:
                        logger.exception("Error procesando evento RabbitMQ: %s", exc)
                        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)

            logger.info(
                "Consumidor M7 escuchando cola '%s' en exchange '%s' (keys=%s)",
                settings.RABBITMQ_M6_QUEUE,
                settings.RABBITMQ_M6_EXCHANGE,
                obtener_routing_keys_configuradas(),
            )
            channel.basic_consume(
                queue=settings.RABBITMQ_M6_QUEUE, on_message_callback=_on_message
            )
            channel.start_consuming()
        except KeyboardInterrupt:
            logger.info("Consumidor M7 detenido por señal de interrupción.")
            break
        except Exception as exc:
            logger.warning(
                "Conexión del consumidor RabbitMQ interrumpida (%s). Reintentando en 2s...",
                exc,
            )
            time.sleep(2.0)
        finally:
            if connection and connection.is_open:
                try:
                    connection.close()
                except Exception as close_exc:
                    logger.debug("Error cerrando conexión RabbitMQ: %s", close_exc)


if __name__ == "__main__":
    iniciar_consumidor_m6()
