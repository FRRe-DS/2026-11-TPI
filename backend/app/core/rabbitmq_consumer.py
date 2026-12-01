"""
Consumidor RabbitMQ adaptable para eventos de viajes (M6 / M9) — RNF-10 / Integración M6.

Soporta de forma transparente ambos formatos acordados en el consorcio:
1. Contrato real M6 (`FRRe-DS/2026-TPI/contratos/m6_viajes/openapi.yml`):
   - Exchange: `m6.events` (configurable con `RABBITMQ_M6_EXCHANGE`, tipo `topic`, duradero).
   - Cola propia de M7: `m7.trips` (configurable con `RABBITMQ_M6_QUEUE`, duradera).
   - Routing keys: `trip.created`, `trip.completed`, `trip.cancelled`.
   - Envelope en inglés/camelCase con `eventId`, `eventType`, `tripId` en raíz, `correlationId`
     y `payload` (`clientId`, `driverId`, `vehicleType`, `closure.distanceKm`,
     `closure.durationSeconds`, `cancelledBy`, `previousState`, `reason`, `secondsSinceCreation`).
2. Catálogo común M7 (`docs/catalogo-eventos.md`):
   - `event_type`: `viaje.creado`, `viaje.finalizado`, `viaje.cancelado`
   - `data`: `viaje_id`, `distancia_real_km`, `tiempo_real_min`, `tipo_vehiculo`, `aplica_cargo`, ...

Garantías:
- Deduplicación idempotente por `eventId` / `event_id` persistida en `claves_idempotencia` (RNF-09).
- Correlación de `trip.created` → `trip.cancelled` por `tripId` para recuperar `vehicleType` y `reservationId`.
- Evaluación de regla de negocio RF-7.4 en M7 cuando `TripCancelled` no incluye bandera booleana.
- Conversión exacta `closure.durationSeconds / 60.0` sin redondeo prematuro.
- Propagación de `correlation_id` / `viaje_id` / `reserva_id` en logs JSON y spans OTel (RNF-14).
"""
import json
import logging
import time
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

EVENTOS_CREACION = {"viaje.creado", "tripcreated", "trip.created"}
EVENTOS_FINALIZACION = {"viaje.finalizado", "tripcompleted", "trip.completed"}
EVENTOS_CANCELACION = {"viaje.cancelado", "tripcancelled", "trip.cancelled"}

# Motivos en los que el cliente queda exento de cargo de cancelación (RF-7.4)
MOTIVOS_EXENTOS_CLIENTE = frozenset(
    {
        "DRIVER_NO_SHOW",
        "VEHICLE_PROBLEM",
        "ORIGIN_UNREACHABLE",
        "SECURITY_INCIDENT",
        "ADMINISTRATIVE_BLOCK",
    }
)

USUARIO_SISTEMA: Dict[str, Any] = {
    "sub": "m7-rabbitmq-consumer",
    "username": "m7-consumer",
    "scopes": [
        "tarifas:read",
        "tarifas:write",
        "pagos:read",
        "pagos:write",
        "OPERADOR",
        "SERVICIO",
    ],
    "payload": {"roles": ["OPERADOR", "SERVICIO"]},
}


def _normalizar_uuid_str(valor: Any) -> Optional[str]:
    if not valor:
        return None
    try:
        return str(uuid.UUID(str(valor).strip()))
    except (ValueError, AttributeError):
        return None


def evaluar_aplica_cargo_cancelacion(
    *,
    aplica_cargo_explicito: Optional[bool],
    cancelled_by: Optional[str],
    previous_state: Optional[str],
    reason: Optional[str],
    seconds_since_creation: Optional[float],
) -> bool:
    """
    Evalúa la regla de negocio de M7 (RF-7.4) para decidir si corresponde cargo por cancelación:
    - Si el evento trae bandera explícita (`aplica_cargo` / `penaltyApplies`), se respeta.
    - En eventos reales de M6 (`TripCancelled`):
      1. `CLIENT_NO_SHOW` siempre aplica cargo.
      2. Motivos ajenos al cliente (`DRIVER_NO_SHOW`, `VEHICLE_PROBLEM`, `ORIGIN_UNREACHABLE`,
         `SECURITY_INCIDENT`, `ADMINISTRATIVE_BLOCK`) nunca aplican cargo.
      3. Si canceló `DRIVER` u `OPERATOR` (salvo `CLIENT_NO_SHOW`), no aplica cargo.
      4. Si canceló `CLIENT`:
         - Con `previousState` en `DRIVER_ARRIVED` o `IN_PROGRESS`: aplica cargo.
         - Con `previousState == PENDING_ARRIVAL`: no aplica si `reason == EXCESSIVE_DELAY`;
           en los demás motivos aplica si transcurrió el tiempo de gracia configurado
           (`CARGO_CANCELACION_GRACIA_SEGUNDOS`, por defecto 300s).
    """
    if aplica_cargo_explicito is not None:
        return bool(aplica_cargo_explicito)

    actor = (cancelled_by or "").strip().upper()
    estado_previo = (previous_state or "").strip().upper()
    motivo_cod = (reason or "").strip().upper()

    if motivo_cod == "CLIENT_NO_SHOW":
        return True
    if motivo_cod in MOTIVOS_EXENTOS_CLIENTE:
        return False
    if actor != "CLIENT":
        return False

    if estado_previo in ("DRIVER_ARRIVED", "IN_PROGRESS"):
        return True

    if estado_previo == "PENDING_ARRIVAL":
        if motivo_cod == "EXCESSIVE_DELAY":
            return False
        segundos = float(seconds_since_creation or 0.0)
        return segundos >= float(settings.CARGO_CANCELACION_GRACIA_SEGUNDOS)

    return False


def normalizar_evento_m6(mensaje: Dict[str, Any]) -> Dict[str, Any]:
    """Traduce un mensaje de M6 (raíz + payload) o del catálogo M7 a una estructura canónica."""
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

    # En el contrato real de M6, `tripId` viaja en la raíz del envelope; también se acepta en payload/data
    viaje_id = _normalizar_uuid_str(
        mensaje.get("tripId")
        or mensaje.get("viaje_id")
        or cuerpo.get("viaje_id")
        or cuerpo.get("tripId")
        or cuerpo.get("trip_id")
    )
    reserva_id = _normalizar_uuid_str(
        mensaje.get("reservationId")
        or mensaje.get("reserva_id")
        or cuerpo.get("reserva_id")
        or cuerpo.get("reservationId")
        or cuerpo.get("reservation_id")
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

    vehiculo_crudo = (
        cuerpo.get("tipo_vehiculo")
        or cuerpo.get("vehicleType")
        or cuerpo.get("vehicle_type")
    )
    vehiculo_norm = str(vehiculo_crudo).strip().lower() if vehiculo_crudo else None
    tipo_vehiculo_informado = vehiculo_norm in ("auto", "moto")
    tipo_vehiculo = vehiculo_norm if tipo_vehiculo_informado else "auto"

    distancia_raw = (
        cuerpo.get("distancia_real_km")
        if cuerpo.get("distancia_real_km") is not None
        else closure.get("distanceKm", cuerpo.get("distanceKm"))
    )
    distancia_km = float(distancia_raw) if distancia_raw is not None else 0.0

    # M6 informa closure.durationSeconds (en segundos); se divide por 60 sin redondeo prematuro
    duracion_min: float
    if cuerpo.get("tiempo_real_min") is not None:
        duracion_min = float(cuerpo["tiempo_real_min"])
    elif cuerpo.get("duracion_real_min") is not None:
        duracion_min = float(cuerpo["duracion_real_min"])
    elif closure.get("durationSeconds") is not None:
        segundos = float(closure["durationSeconds"])
        duracion_min = segundos / 60.0 if segundos > 0 else 0.0
    elif cuerpo.get("durationSeconds") is not None:
        segundos = float(cuerpo["durationSeconds"])
        duracion_min = segundos / 60.0 if segundos > 0 else 0.0
    else:
        duracion_min = 0.0

    # Campos de cancelación (M6 real + bandera explícita de catálogo)
    aplica_cargo_explicito: Optional[bool] = None
    if "aplica_cargo" in cuerpo:
        aplica_cargo_explicito = bool(cuerpo["aplica_cargo"])
    elif "penaltyApplies" in cuerpo:
        aplica_cargo_explicito = bool(cuerpo["penaltyApplies"])
    elif "hasPenalty" in cuerpo:
        aplica_cargo_explicito = bool(cuerpo["hasPenalty"])

    cancelled_by = cuerpo.get("cancelledBy") or cuerpo.get("cancelado_por")
    previous_state = cuerpo.get("previousState") or cuerpo.get("estado_previo")
    reason_code = cuerpo.get("reason")
    detail_text = cuerpo.get("detail")
    seconds_since_creation_raw = cuerpo.get("secondsSinceCreation")
    seconds_since_creation = (
        float(seconds_since_creation_raw)
        if seconds_since_creation_raw is not None
        else None
    )

    aplica_cargo = evaluar_aplica_cargo_cancelacion(
        aplica_cargo_explicito=aplica_cargo_explicito,
        cancelled_by=str(cancelled_by) if cancelled_by is not None else None,
        previous_state=str(previous_state) if previous_state is not None else None,
        reason=str(reason_code) if reason_code is not None else None,
        seconds_since_creation=seconds_since_creation,
    )

    if cuerpo.get("motivo"):
        motivo = str(cuerpo["motivo"]).strip()
    elif reason_code and detail_text:
        motivo = f"{str(reason_code).strip()}: {str(detail_text).strip()}"
    elif reason_code:
        partes = [str(reason_code).strip()]
        if cancelled_by:
            partes.append(f"actor={str(cancelled_by).strip()}")
        if previous_state:
            partes.append(f"estado_previo={str(previous_state).strip()}")
        motivo = " | ".join(partes)
    else:
        motivo = "Cancelación de viaje"
    motivo = motivo[:500]

    metodo_raw = str(
        cuerpo.get("metodo") or cuerpo.get("paymentMethod") or ""
    ).strip().lower()
    metodo = (
        metodo_raw
        if metodo_raw in ("tarjeta", "efectivo", "billetera_virtual")
        else None
    )

    tipo_normalizado = raw_type.lower()
    if tipo_normalizado in EVENTOS_CREACION:
        accion = "viaje.creado"
    elif tipo_normalizado in EVENTOS_FINALIZACION:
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
        "tipo_vehiculo_informado": tipo_vehiculo_informado,
        "distancia_km": distancia_km,
        "duracion_min": duracion_min,
        "aplica_cargo": aplica_cargo,
        "motivo": motivo,
        "metodo": metodo,
    }


def _guardar_contexto_viaje(db: Session, evento: Dict[str, Any]) -> None:
    """Persiste `tipo_vehiculo` y `reserva_id` desde `TripCreated` para correlacionar `TripCancelled`."""
    viaje_id = evento.get("viaje_id")
    if not viaje_id:
        return
    clave = f"trip-ctx:{viaje_id}"[:255]
    datos_ctx = {
        "viaje_id": viaje_id,
        "tipo_vehiculo": evento["tipo_vehiculo"],
        "reserva_id": evento.get("reserva_id"),
        "cliente_id": evento.get("cliente_id"),
        "beneficiario_id": evento.get("beneficiario_id"),
    }
    existente = db.scalar(
        select(ClaveIdempotencia).where(ClaveIdempotencia.clave == clave)
    )
    if existente is not None:
        existente.respuesta_json = datos_ctx
        db.commit()
        return

    db.add(
        ClaveIdempotencia(
            clave=clave,
            endpoint="rabbitmq:m6:trip_created",
            request_hash=calcular_hash_cuerpo(datos_ctx),
            estado="completada",
            status_code=200,
            respuesta_json=datos_ctx,
        )
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()


def _obtener_contexto_viaje(db: Session, viaje_id: Optional[str]) -> Dict[str, Any]:
    """Recupera el contexto previamente guardado desde `TripCreated` por `tripId`."""
    if not viaje_id:
        return {}
    clave = f"trip-ctx:{viaje_id}"[:255]
    registro = db.scalar(
        select(ClaveIdempotencia).where(ClaveIdempotencia.clave == clave)
    )
    if registro is not None and isinstance(registro.respuesta_json, dict):
        return registro.respuesta_json
    return {}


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
        if evento["event_type"] not in (
            "viaje.creado",
            "viaje.finalizado",
            "viaje.cancelado",
        ):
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

        if evento["event_type"] == "viaje.creado":
            _guardar_contexto_viaje(db, evento)
            resultado = {
                "accion": "contexto_guardado",
                "viaje_id": evento["viaje_id"],
                "tipo_vehiculo": evento["tipo_vehiculo"],
                "reserva_id": evento["reserva_id"],
            }

        elif evento["event_type"] == "viaje.finalizado":
            viaje_id = evento["viaje_id"]
            if not viaje_id:
                resultado = {"accion": "omitido_sin_viaje_id"}
            else:
                ctx = _obtener_contexto_viaje(db, viaje_id)
                tipo_vehiculo = (
                    evento["tipo_vehiculo"]
                    if evento["tipo_vehiculo_informado"]
                    else ctx.get("tipo_vehiculo", "auto")
                )
                reserva_id = evento["reserva_id"] or ctx.get("reserva_id")
                cliente_id = evento["cliente_id"] or ctx.get("cliente_id")
                beneficiario_id = evento["beneficiario_id"] or ctx.get("beneficiario_id")

                datos_tf = TarifaFinalNuevaV1(
                    tipo_vehiculo=tipo_vehiculo,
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

                # Contrato v1.1.0: `metodo` es opcional; M6 no manda paymentMethod,
                # por lo que M7 resuelve el medio predeterminado del cliente o efectivo.
                if cliente_id and beneficiario_id:
                    total = float(tarifa_final["desglose"]["total"])
                    datos_pago = PagoNuevoV1(
                        viaje_id=uuid.UUID(viaje_id),
                        reserva_id=uuid.UUID(reserva_id) if reserva_id else None,
                        cliente_id=uuid.UUID(cliente_id),
                        beneficiario_id=uuid.UUID(beneficiario_id),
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
            else:
                ctx = _obtener_contexto_viaje(db, evento["viaje_id"])
                tipo_vehiculo = (
                    evento["tipo_vehiculo"]
                    if evento["tipo_vehiculo_informado"]
                    else ctx.get("tipo_vehiculo", "auto")
                )
                reserva_id = evento["reserva_id"] or ctx.get("reserva_id")
                cliente_id = evento["cliente_id"] or ctx.get("cliente_id")

                if cliente_id and (evento["viaje_id"] or reserva_id):
                    metodo_cargo = (
                        evento["metodo"]
                        if evento["metodo"] in ("tarjeta", "billetera_virtual")
                        else None
                    )
                    datos_cargo = CargoCancelacionNuevoV1(
                        viaje_id=(
                            uuid.UUID(evento["viaje_id"]) if evento["viaje_id"] else None
                        ),
                        reserva_id=uuid.UUID(reserva_id) if reserva_id else None,
                        cliente_id=uuid.UUID(cliente_id),
                        tipo_vehiculo=tipo_vehiculo,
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


def iniciar_consumidor_m6(max_reintentos_conexion: int = 10) -> None:
    """Inicia el worker bloqueante que crea la cola `m7.trips` y escucha eventos de M6 con reconexión."""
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

    intentos_fallidos = 0
    while True:
        connection = None
        try:
            connection = pika.BlockingConnection(params)
            intentos_fallidos = 0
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
            intentos_fallidos += 1
            if intentos_fallidos >= max_reintentos_conexion:
                raise
            espera = min(2 * intentos_fallidos, 15)
            logger.warning(
                "RabbitMQ no disponible (intento %d/%d): %s. Reintentando en %ds...",
                intentos_fallidos,
                max_reintentos_conexion,
                exc,
                espera,
            )
            time.sleep(espera)
        finally:
            if connection and connection.is_open:
                try:
                    connection.close()
                except Exception as close_exc:
                    logger.debug("Error cerrando conexión RabbitMQ: %s", close_exc)


if __name__ == "__main__":
    iniciar_consumidor_m6()
