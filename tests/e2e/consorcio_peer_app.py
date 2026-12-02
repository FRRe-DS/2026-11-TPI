"""
Servicios pares del consorcio (M4, M6, M8 y M9) para pruebas E2E distribuidas (RNF-07).

Cada contenedor ejecuta este proceso configurado por `MODULO_ROL` (`m4`, `m6`, `m8`, `m9`)
en su propio puerto dentro de la red Docker, validando JWT reales contra M1 (Keycloak),
propagando `X-Correlation-ID` y comunicándose mediante HTTP y RabbitMQ reales.
"""
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import logging
import math
import os
import threading
import time
from typing import Any, Dict, List, Optional
import uuid

from fastapi import Depends, FastAPI, Query, Request, status
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import httpx
import pika
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.security import decodificar_token, extraer_alcances

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("consorcio.peer")

MODULO_ROL = os.getenv("MODULO_ROL", "m4").strip().lower()
PORT = int(os.getenv("PORT", "8004"))
AUTH_DISABLED = os.getenv("AUTH_DISABLED", "false").lower() in ("true", "1", "yes")
RABBITMQ_HOST = os.getenv("RABBITMQ_HOST", "rabbitmq")
RABBITMQ_PORT = int(os.getenv("RABBITMQ_PORT", "5672"))
RABBITMQ_USER = os.getenv("RABBITMQ_USER", "guest")
RABBITMQ_PASSWORD = os.getenv("RABBITMQ_PASSWORD", "guest")
RABBITMQ_VHOST = os.getenv("RABBITMQ_VHOST", "/")
RABBITMQ_M6_EXCHANGE = os.getenv("RABBITMQ_EXCHANGE", "m6.events")
RABBITMQ_M7_EXCHANGE = os.getenv("RABBITMQ_M7_EXCHANGE", "transporte.eventos")
M4_UBICACION_URL = os.getenv("M4_UBICACION_URL", "http://m4_ubicacion:8004").rstrip("/")
M7_TARIFAS_URL = os.getenv("M7_TARIFAS_URL", "http://api:8000").rstrip("/")

bearer_scheme = HTTPBearer(auto_error=False)

# Almacenamiento en memoria por contenedor de módulo par
_viajes_m6: Dict[str, Dict[str, Any]] = {}
_reservas_m9: Dict[str, Dict[str, Any]] = {}
_eventos_m8: List[Dict[str, Any]] = []
_comprobantes_m8: Dict[str, Dict[str, Any]] = {}
_m8_lock = threading.Lock()
_stop_m8 = threading.Event()


def _ahora_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


async def exigir_jwt(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> Dict[str, Any]:
    if AUTH_DISABLED and credentials is None:
        return {"sub": "dev-peer", "scopes": []}
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise StarletteHTTPException(
            status_code=401, detail="Falta encabezado Authorization Bearer."
        )
    payload = decodificar_token(credentials.credentials)
    return {
        "sub": payload.get("sub", ""),
        "scopes": list(extraer_alcances(payload)),
        "token": credentials.credentials,
    }


def _publicar_amqp(exchange: str, routing_key: str, cuerpo: Dict[str, Any], corr_id: str) -> None:
    creds = pika.PlainCredentials(RABBITMQ_USER, RABBITMQ_PASSWORD)
    params = pika.ConnectionParameters(
        host=RABBITMQ_HOST,
        port=RABBITMQ_PORT,
        virtual_host=RABBITMQ_VHOST,
        credentials=creds,
        socket_timeout=3.0,
    )
    conn = pika.BlockingConnection(params)
    try:
        ch = conn.channel()
        ch.exchange_declare(exchange=exchange, exchange_type="topic", durable=True)
        ch.basic_publish(
            exchange=exchange,
            routing_key=routing_key,
            body=json.dumps(cuerpo, default=str),
            properties=pika.BasicProperties(
                content_type="application/json",
                delivery_mode=2,
                headers={"X-Correlation-ID": corr_id, "X-Request-Id": corr_id},
            ),
        )
    finally:
        if conn.is_open:
            conn.close()


def _loop_consumidor_m8() -> None:
    """Escucha eventos emitidos por M7 en el exchange `transporte.eventos` (`m7.#`)."""
    creds = pika.PlainCredentials(RABBITMQ_USER, RABBITMQ_PASSWORD)
    params = pika.ConnectionParameters(
        host=RABBITMQ_HOST,
        port=RABBITMQ_PORT,
        virtual_host=RABBITMQ_VHOST,
        credentials=creds,
        heartbeat=30,
    )
    while not _stop_m8.is_set():
        conn = None
        try:
            conn = pika.BlockingConnection(params)
            ch = conn.channel()
            ch.exchange_declare(
                exchange=RABBITMQ_M7_EXCHANGE, exchange_type="topic", durable=True
            )
            ch.queue_declare(queue="m8.eventos_m7", durable=True)
            ch.queue_bind(
                exchange=RABBITMQ_M7_EXCHANGE, queue="m8.eventos_m7", routing_key="m7.#"
            )

            for method, props, body in ch.consume("m8.eventos_m7", inactivity_timeout=1.0):
                if _stop_m8.is_set():
                    break
                if method is None:
                    continue
                try:
                    evento = json.loads(body.decode("utf-8"))
                    data = evento.get("data") or {}
                    corr_id = (
                        evento.get("correlation_id")
                        or (props.headers or {}).get("X-Request-Id")
                        or ""
                    )
                    registro = {
                        "notificacion_id": str(uuid.uuid4()),
                        "event_id": evento.get("event_id"),
                        "event_type": evento.get("event_type"),
                        "routing_key": method.routing_key,
                        "correlation_id": corr_id,
                        "recibido_en": _ahora_iso(),
                        "data": data,
                    }
                    with _m8_lock:
                        _eventos_m8.append(registro)
                        pago_id = data.get("pago_id")
                        if pago_id:
                            _comprobantes_m8[str(pago_id)] = {
                                "comprobante_id": f"cmp-{pago_id}",
                                "pago_id": str(pago_id),
                                "viaje_id": data.get("viaje_id"),
                                "reserva_id": data.get("reserva_id"),
                                "cliente_id": data.get("cliente_id"),
                                "evento_origen": evento.get("event_type"),
                                "correlation_id": corr_id,
                                "estado": "emitido",
                                "emitido_en": _ahora_iso(),
                            }
                    ch.basic_ack(delivery_tag=method.delivery_tag)
                except Exception as exc:
                    logger.warning("Error en consumidor M8: %s", exc)
                    ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
        except Exception as exc:
            logger.warning("M8 esperando conexión RabbitMQ (%s)...", exc)
            time.sleep(1.5)
        finally:
            if conn and conn.is_open:
                try:
                    conn.close()
                except Exception as close_exc:
                    logger.debug("Error cerrando conexión AMQP en M8: %s", close_exc)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    hilo = None
    if MODULO_ROL == "m8":
        _stop_m8.clear()
        hilo = threading.Thread(target=_loop_consumidor_m8, daemon=True)
        hilo.start()
    yield
    if hilo is not None:
        _stop_m8.set()


app = FastAPI(title=f"Consorcio Peer ({MODULO_ROL.upper()})", lifespan=lifespan)


@app.middleware("http")
async def propagar_correlacion(request: Request, call_next):
    corr_id = (
        request.headers.get("X-Correlation-ID")
        or request.headers.get("X-Request-Id")
        or str(uuid.uuid4())
    )
    request.state.correlation_id = corr_id
    resp = await call_next(request)
    resp.headers["X-Correlation-ID"] = corr_id
    resp.headers["X-Request-Id"] = corr_id
    return resp


@app.get("/health")
def health() -> Dict[str, str]:
    return {"status": "ok", "service": f"{MODULO_ROL}-consorcio-e2e"}


# ---------------------------------------------------------------------------
# M4 — Ubicación y Rutas
# ---------------------------------------------------------------------------
def _haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    radio_tierra = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(dlng / 2) ** 2
    )
    recta = 2 * radio_tierra * math.asin(math.sqrt(a))
    # Factor urbano de traza vial 1.30x (mínimo 1.0 km si puntos coinciden)
    return round(max(recta * 1.30, 1.0), 2)


@app.get("/api/v1/rutas/estimacion")
def estimar_ruta_m4(
    origen_lat: float = Query(...),
    origen_lng: float = Query(...),
    destino_lat: float = Query(...),
    destino_lng: float = Query(...),
    tipo_vehiculo: str = Query(default="auto"),
    _auth: Dict[str, Any] = Depends(exigir_jwt),
) -> Dict[str, Any]:
    dist_km = _haversine_km(origen_lat, origen_lng, destino_lat, destino_lng)
    vel_kmh = 32.0 if tipo_vehiculo.lower() == "moto" else 26.0
    dur_min = round(max((dist_km / vel_kmh) * 60.0, 3.0), 2)
    return {
        "distancia_km": dist_km,
        "duracion_min": dur_min,
        "duracion_estimada_min": dur_min,
        "tipo_vehiculo": tipo_vehiculo.lower(),
    }


# ---------------------------------------------------------------------------
# M6 — Gestión de Viajes (HTTP + publicación en exchange `m6.events`)
# ---------------------------------------------------------------------------
class ViajeNuevoM6(BaseModel):
    viaje_id: Optional[str] = None
    cliente_id: str
    beneficiario_id: str
    reserva_id: Optional[str] = None
    tipo_vehiculo: str = Field(default="auto")
    metodo: Optional[str] = None


class FinalizarViajeM6(BaseModel):
    distancia_km: float = Field(..., gt=0)
    duracion_segundos: int = Field(..., gt=0)
    metodo: Optional[str] = None


class CancelarViajeM6(BaseModel):
    aplica_cargo: bool = True
    motivo: str = "Cancelación luego de asignación de conductor"
    metodo: Optional[str] = None


@app.post("/api/v1/viajes", status_code=status.HTTP_201_CREATED)
def crear_viaje_m6(
    datos: ViajeNuevoM6,
    _auth: Dict[str, Any] = Depends(exigir_jwt),
) -> Dict[str, Any]:
    vid = datos.viaje_id or str(uuid.uuid4())
    registro = {
        "id": vid,
        "viaje_id": vid,
        "cliente_id": datos.cliente_id,
        "beneficiario_id": datos.beneficiario_id,
        "reserva_id": datos.reserva_id,
        "tipo_vehiculo": datos.tipo_vehiculo.lower(),
        "metodo": datos.metodo,
        "estado": "en_curso",
        "creado_en": _ahora_iso(),
    }
    _viajes_m6[vid] = registro
    return registro


@app.get("/api/v1/viajes/{viaje_id}")
def obtener_viaje_m6(
    viaje_id: str,
    _auth: Dict[str, Any] = Depends(exigir_jwt),
) -> Any:
    viaje = _viajes_m6.get(viaje_id)
    if viaje is None:
        return JSONResponse(status_code=404, content={"detail": "Viaje no encontrado en M6"})
    return viaje


@app.post("/api/v1/viajes/{viaje_id}/finalizar")
def finalizar_viaje_m6(
    viaje_id: str,
    datos: FinalizarViajeM6,
    request: Request,
    _auth: Dict[str, Any] = Depends(exigir_jwt),
) -> Any:
    viaje = _viajes_m6.get(viaje_id)
    if viaje is None:
        return JSONResponse(status_code=404, content={"detail": "Viaje no encontrado en M6"})

    viaje["estado"] = "finalizado"
    viaje["distancia_real_km"] = datos.distancia_km
    viaje["duracion_segundos"] = datos.duracion_segundos
    if datos.metodo:
        viaje["metodo"] = datos.metodo

    corr_id = request.state.correlation_id
    evento_id = str(uuid.uuid4())
    payload_evento: Dict[str, Any] = {
        "tripId": viaje_id,
        "reservationId": viaje.get("reserva_id"),
        "clientId": viaje["cliente_id"],
        "driverId": viaje["beneficiario_id"],
        "vehicleType": viaje["tipo_vehiculo"],
        "closure": {
            "distanceKm": datos.distancia_km,
            "durationSeconds": datos.duracion_segundos,
        },
    }
    if viaje.get("metodo"):
        payload_evento["paymentMethod"] = viaje["metodo"]

    mensaje = {
        "eventId": evento_id,
        "eventType": "TripCompleted",
        "occurredAt": _ahora_iso(),
        "correlationId": corr_id,
        "payload": payload_evento,
    }
    _publicar_amqp(RABBITMQ_M6_EXCHANGE, "trip.completed", mensaje, corr_id)
    return {**viaje, "event_id": evento_id, "correlation_id": corr_id}


@app.post("/api/v1/viajes/{viaje_id}/cancelar")
def cancelar_viaje_m6(
    viaje_id: str,
    datos: CancelarViajeM6,
    request: Request,
    _auth: Dict[str, Any] = Depends(exigir_jwt),
) -> Any:
    viaje = _viajes_m6.get(viaje_id)
    if viaje is None:
        return JSONResponse(status_code=404, content={"detail": "Viaje no encontrado en M6"})

    viaje["estado"] = "cancelado"
    corr_id = request.state.correlation_id
    evento_id = str(uuid.uuid4())
    payload_evento: Dict[str, Any] = {
        "tripId": viaje_id,
        "reservationId": viaje.get("reserva_id"),
        "clientId": viaje["cliente_id"],
        "vehicleType": viaje["tipo_vehiculo"],
        "penaltyApplies": datos.aplica_cargo,
        "reason": datos.motivo,
    }
    if datos.metodo or viaje.get("metodo"):
        payload_evento["paymentMethod"] = datos.metodo or viaje.get("metodo")

    mensaje = {
        "eventId": evento_id,
        "eventType": "TripCancelled",
        "occurredAt": _ahora_iso(),
        "correlationId": corr_id,
        "payload": payload_evento,
    }
    _publicar_amqp(RABBITMQ_M6_EXCHANGE, "trip.cancelled", mensaje, corr_id)
    return {**viaje, "event_id": evento_id, "correlation_id": corr_id}


# ---------------------------------------------------------------------------
# M8 — Notificaciones y Comprobantes (consume `transporte.eventos`)
# ---------------------------------------------------------------------------
@app.get("/api/v1/comprobantes/pagos/{pago_id}")
def obtener_comprobante_m8(
    pago_id: str,
    _auth: Dict[str, Any] = Depends(exigir_jwt),
) -> Any:
    with _m8_lock:
        comp = _comprobantes_m8.get(pago_id)
    if comp is None:
        return JSONResponse(
            status_code=404, content={"detail": "Comprobante aún no generado en M8"}
        )
    return comp


@app.get("/api/v1/notificaciones")
def listar_notificaciones_m8(
    correlation_id: Optional[str] = Query(default=None),
    event_type: Optional[str] = Query(default=None),
    pago_id: Optional[str] = Query(default=None),
    liquidacion_id: Optional[str] = Query(default=None),
    _auth: Dict[str, Any] = Depends(exigir_jwt),
) -> Dict[str, Any]:
    with _m8_lock:
        items = list(_eventos_m8)

    if correlation_id:
        items = [e for e in items if e.get("correlation_id") == correlation_id]
    if event_type:
        items = [e for e in items if e.get("event_type") == event_type]
    if pago_id:
        items = [e for e in items if str((e.get("data") or {}).get("pago_id")) == pago_id]
    if liquidacion_id:
        items = [
            e
            for e in items
            if str((e.get("data") or {}).get("liquidacion_id")) == liquidacion_id
        ]
    return {"total": len(items), "items": items}


# ---------------------------------------------------------------------------
# M9 — Gestión de Reservas (cotiza en M7 -> M4 y expone reservas a M7)
# ---------------------------------------------------------------------------
class ReservaNuevaM9(BaseModel):
    reserva_id: Optional[str] = None
    cliente_id: str
    tipo_vehiculo: str = "auto"
    origen_lat: Optional[float] = None
    origen_lng: Optional[float] = None
    destino_lat: Optional[float] = None
    destino_lng: Optional[float] = None


@app.post("/api/v1/reservas", status_code=status.HTTP_201_CREATED)
def crear_reserva_m9(
    datos: ReservaNuevaM9,
    request: Request,
    auth: Dict[str, Any] = Depends(exigir_jwt),
) -> Dict[str, Any]:
    rid = datos.reserva_id or str(uuid.uuid4())
    corr_id = request.state.correlation_id
    estimacion = None

    if (
        datos.origen_lat is not None
        and datos.origen_lng is not None
        and datos.destino_lat is not None
        and datos.destino_lng is not None
    ):
        headers = {"X-Correlation-ID": corr_id}
        if auth.get("token"):
            headers["Authorization"] = f"Bearer {auth['token']}"
        with httpx.Client(timeout=5.0) as client:
            r_est = client.post(
                f"{M7_TARIFAS_URL}/api/v1/tarifas/estimaciones",
                json={
                    "tipo_vehiculo": datos.tipo_vehiculo.lower(),
                    "origen_lat": datos.origen_lat,
                    "origen_lng": datos.origen_lng,
                    "destino_lat": datos.destino_lat,
                    "destino_lng": datos.destino_lng,
                },
                headers=headers,
            )
            if r_est.status_code == 200:
                estimacion = r_est.json()

    reserva = {
        "id": rid,
        "reserva_id": rid,
        "cliente_id": datos.cliente_id,
        "tipo_vehiculo": datos.tipo_vehiculo.lower(),
        "estado": "confirmada",
        "estimacion": estimacion,
        "creada_en": _ahora_iso(),
    }
    _reservas_m9[rid] = reserva
    return reserva


@app.get("/api/v1/reservas/{reserva_id}")
def obtener_reserva_m9(
    reserva_id: str,
    _auth: Dict[str, Any] = Depends(exigir_jwt),
) -> Any:
    reserva = _reservas_m9.get(reserva_id)
    if reserva is None:
        return JSONResponse(status_code=404, content={"detail": "Reserva no encontrada en M9"})
    return reserva


@app.post("/api/v1/reservas/{reserva_id}/cancelar")
def cancelar_reserva_m9(
    reserva_id: str,
    _auth: Dict[str, Any] = Depends(exigir_jwt),
) -> Any:
    reserva = _reservas_m9.get(reserva_id)
    if reserva is None:
        return JSONResponse(status_code=404, content={"detail": "Reserva no encontrada en M9"})
    reserva["estado"] = "cancelada"
    return reserva


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=PORT)
