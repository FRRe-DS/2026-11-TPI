"""
Tests del consumidor RabbitMQ adaptable para eventos reales de M6/M9 (RNF-10 / RF-7.4).
Incluye los payloads exactos confirmados por M6 (`trip.created`, `trip.completed`, `trip.cancelled`)
y compatibilidad con el catálogo en español (`viaje.finalizado`, `viaje.cancelado`).
"""
import uuid

from sqlalchemy import select

from app.core.rabbitmq_consumer import (
    evaluar_aplica_cargo_cancelacion,
    normalizar_evento_m6,
    obtener_routing_keys_configuradas,
    procesar_evento_m6,
)
from app.models.medios_pago import MedioPagoContrato
from app.models.pagos import PagoContrato
from app.models.tarifas import TarifaFinal


def test_procesar_evento_trip_completed_real_de_m6_con_tripid_en_raiz_y_deduplicacion(
    db_session,
):
    # Payload exacto confirmado por M6: tripId en la raíz, sin paymentMethod
    viaje_id = "7b0e3a8e-4f7c-4d1a-9a52-1f0c2f9d6b11"
    cliente_id = "3f1b2c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
    driver_id = "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"
    event_id = "a1b2c3d4-1111-4222-8333-444455556666"

    # El cliente tiene tarjeta predeterminada (contrato v1.1.0)
    db_session.add(
        MedioPagoContrato(
            id=str(uuid.uuid4()),
            cliente_id=cliente_id,
            tipo="tarjeta",
            token_pasarela="tok_m6_test_123",
            ultimos_4="4242",
            alias="Visa M6",
            predeterminado=True,
            activo=True,
        )
    )
    db_session.commit()

    evento_m6_real = {
        "eventId": event_id,
        "eventType": "TripCompleted",
        "eventVersion": 1,
        "occurredAt": "2026-12-01T15:22:00.000Z",
        "tripId": viaje_id,
        "correlationId": "corr-12345",
        "payload": {
            "clientId": cliente_id,
            "driverId": driver_id,
            "vehicleId": "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5e",
            "vehicleType": "AUTO",
            "closure": {
                "distanceKm": 6.4,
                "durationSeconds": 900,  # 15 min -> 500 + 6.4*150 (960) + 15*50 (750) = 2210
                "finalLatitude": -27.46,
                "finalLongitude": -58.98,
            },
            "startedAt": "2026-12-01T15:07:00.000Z",
            "completedAt": "2026-12-01T15:22:00.000Z",
            "durationMinutes": 15,
        },
    }

    res1 = procesar_evento_m6(evento_m6_real, db_session)
    assert res1["status"] == "procesado"
    assert res1["event_type"] == "viaje.finalizado"
    assert res1["resultado"]["tarifa_final"]["desglose"]["total"] == 2210.0
    assert res1["resultado"]["pago_registrado"] is True

    tf = db_session.scalar(select(TarifaFinal).where(TarifaFinal.viaje_id == viaje_id))
    assert tf is not None
    pago = db_session.scalar(
        select(PagoContrato).where(PagoContrato.viaje_id == viaje_id)
    )
    assert pago is not None
    assert pago.metodo == "tarjeta"
    assert pago.estado == "pendiente"
    assert float(pago.monto) == 2210.0

    # Reentrega del mismo eventId -> deduplicado sin duplicar cobro (RNF-09)
    res2 = procesar_evento_m6(evento_m6_real, db_session)
    assert res2["status"] == "duplicado"


def test_trip_created_correlaciona_vehiculo_y_reserva_para_trip_cancelled_real_de_m6(
    db_session,
):
    viaje_id = "7b0e3a8e-4f7c-4d1a-9a52-1f0c2f9d6b11"
    reserva_id = str(uuid.uuid4())
    cliente_id = "3f1b2c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
    driver_id = "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"

    # 1. Llega trip.created con vehicleType MOTO y reservationId
    ev_created = {
        "eventId": str(uuid.uuid4()),
        "eventType": "TripCreated",
        "eventVersion": 1,
        "tripId": viaje_id,
        "correlationId": "corr-create-1",
        "payload": {
            "clientId": cliente_id,
            "driverId": driver_id,
            "vehicleType": "MOTO",
            "reservationId": reserva_id,
        },
    }
    res_created = procesar_evento_m6(ev_created, db_session)
    assert res_created["status"] == "procesado"
    assert res_created["resultado"]["accion"] == "contexto_guardado"
    assert res_created["resultado"]["tipo_vehiculo"] == "moto"

    # 2. Llega trip.cancelled real de M6 (sin vehicleType, sin reservationId, sin penaltyApplies)
    ev_cancelled = {
        "eventId": "b2c3d4e5-2222-4333-8444-555566667777",
        "eventType": "TripCancelled",
        "eventVersion": 1,
        "occurredAt": "2026-12-01T15:10:00.000Z",
        "tripId": viaje_id,
        "correlationId": "corr-67890",
        "payload": {
            "requestId": "0c6a4f0e-8f43-4d3b-a3b7-6a1f2c8e9d10",
            "clientId": cliente_id,
            "driverId": driver_id,
            "cancelledBy": "CLIENT",
            "reason": "EXCESSIVE_DELAY",
            "previousState": "DRIVER_ARRIVED",
            "requiresRedispatch": False,
            "secondsSinceCreation": 480,
        },
    }
    res_cancelled = procesar_evento_m6(ev_cancelled, db_session)
    assert res_cancelled["status"] == "procesado"
    assert res_cancelled["resultado"]["accion"] == "cargo_registrado"

    # Verifica que usó la tarifa de MOTO (250.0) y asoció reserva_id del TripCreated previo
    pago_cargo = db_session.scalar(
        select(PagoContrato).where(PagoContrato.viaje_id == viaje_id)
    )
    assert pago_cargo is not None
    assert pago_cargo.concepto == "cargo_cancelacion"
    assert pago_cargo.reserva_id == reserva_id
    assert float(pago_cargo.monto) == 250.0
    assert pago_cargo.estado == "pendiente"
    assert pago_cargo.metodo is None  # Cliente sin tarjeta aún (contrato v1.1.0)


def test_regla_rf74_cargo_cancelacion_en_trip_cancelled_m6(db_session):
    # Casos que NO deben cobrar cargo al cliente
    assert (
        evaluar_aplica_cargo_cancelacion(
            aplica_cargo_explicito=None,
            cancelled_by="DRIVER",
            previous_state="PENDING_ARRIVAL",
            reason="DRIVER_NO_SHOW",
            seconds_since_creation=600,
        )
        is False
    )
    assert (
        evaluar_aplica_cargo_cancelacion(
            aplica_cargo_explicito=None,
            cancelled_by="CLIENT",
            previous_state="PENDING_ARRIVAL",
            reason="CHANGE_OF_PLANS",
            seconds_since_creation=120,  # Dentro de los 300s de gracia
        )
        is False
    )
    assert (
        evaluar_aplica_cargo_cancelacion(
            aplica_cargo_explicito=None,
            cancelled_by="CLIENT",
            previous_state="PENDING_ARRIVAL",
            reason="EXCESSIVE_DELAY",
            seconds_since_creation=500,  # Demora antes de llegar
        )
        is False
    )
    assert (
        evaluar_aplica_cargo_cancelacion(
            aplica_cargo_explicito=None,
            cancelled_by="CLIENT",
            previous_state="DRIVER_ARRIVED",
            reason="VEHICLE_PROBLEM",
            seconds_since_creation=500,
        )
        is False
    )

    # Casos que SÍ deben cobrar cargo al cliente
    assert (
        evaluar_aplica_cargo_cancelacion(
            aplica_cargo_explicito=None,
            cancelled_by="DRIVER",
            previous_state="DRIVER_ARRIVED",
            reason="CLIENT_NO_SHOW",
            seconds_since_creation=350,
        )
        is True
    )
    assert (
        evaluar_aplica_cargo_cancelacion(
            aplica_cargo_explicito=None,
            cancelled_by="CLIENT",
            previous_state="PENDING_ARRIVAL",
            reason="CHANGE_OF_PLANS",
            seconds_since_creation=360,  # Superó los 300s de gracia
        )
        is True
    )

    # Verifica end-to-end que una cancelación exenta NO crea cargo en DB
    viaje_exento = str(uuid.uuid4())
    ev_exento = {
        "eventId": str(uuid.uuid4()),
        "eventType": "TripCancelled",
        "tripId": viaje_exento,
        "payload": {
            "clientId": str(uuid.uuid4()),
            "driverId": str(uuid.uuid4()),
            "cancelledBy": "DRIVER",
            "reason": "VEHICLE_PROBLEM",
            "previousState": "PENDING_ARRIVAL",
            "secondsSinceCreation": 600,
        },
    }
    res_exento = procesar_evento_m6(ev_exento, db_session)
    assert res_exento["status"] == "procesado"
    assert res_exento["resultado"]["accion"] == "sin_cargo"
    assert (
        db_session.scalar(
            select(PagoContrato).where(PagoContrato.viaje_id == viaje_exento)
        )
        is None
    )


def test_procesar_evento_viaje_finalizado_formato_catalogo_m7(db_session):
    viaje_id = str(uuid.uuid4())
    evento_catalogo = {
        "event_id": str(uuid.uuid4()),
        "event_type": "viaje.finalizado",
        "correlation_id": "corr-cat-200",
        "data": {
            "viaje_id": viaje_id,
            "tipo_vehiculo": "moto",
            "distancia_real_km": 5.0,
            "tiempo_real_min": 10.0,  # 350 + 500 + 350 = 1200
        },
    }

    res = procesar_evento_m6(evento_catalogo, db_session)
    assert res["status"] == "procesado"
    assert res["resultado"]["tarifa_final"]["desglose"]["total"] == 1200.0


def test_trip_completed_sin_payment_method_usa_efectivo_por_defecto_v1_1(db_session):
    viaje_id = str(uuid.uuid4())
    cliente_id = str(uuid.uuid4())
    driver_id = str(uuid.uuid4())

    evento_m6_sin_metodo = {
        "eventId": str(uuid.uuid4()),
        "eventType": "TripCompleted",
        "tripId": viaje_id,
        "payload": {
            "clientId": cliente_id,
            "driverId": driver_id,
            "vehicleType": "AUTO",
            "closure": {"distanceKm": 10.0, "durationSeconds": 1200},
        },
    }
    res = procesar_evento_m6(evento_m6_sin_metodo, db_session)
    assert res["status"] == "procesado"
    assert res["resultado"]["pago_registrado"] is True

    pago = db_session.scalar(
        select(PagoContrato).where(PagoContrato.viaje_id == viaje_id)
    )
    assert pago is not None
    assert pago.metodo == "efectivo"
    assert pago.estado == "aprobado"


def test_evento_desconocido_se_ignora_sin_error(db_session):
    res = procesar_evento_m6(
        {"event_id": str(uuid.uuid4()), "event_type": "DriverArrived", "payload": {}},
        db_session,
    )
    assert res["status"] == "ignorado"


def test_normalizar_evento_m6_convierte_duration_seconds_sin_redondeo_prematuro():
    ev = normalizar_evento_m6(
        {
            "eventId": "ev-1",
            "eventType": "TripCompleted",
            "tripId": str(uuid.uuid4()),
            "payload": {
                "vehicleType": "MOTO",
                "closure": {"distanceKm": 4.2, "durationSeconds": 100},
            },
        }
    )
    assert ev["event_type"] == "viaje.finalizado"
    assert ev["tipo_vehiculo"] == "moto"
    assert ev["distancia_km"] == 4.2
    assert abs(ev["duracion_min"] - (100.0 / 60.0)) < 1e-9
    assert "trip.created" in obtener_routing_keys_configuradas()
    assert "trip.completed" in obtener_routing_keys_configuradas()
    assert "trip.cancelled" in obtener_routing_keys_configuradas()
