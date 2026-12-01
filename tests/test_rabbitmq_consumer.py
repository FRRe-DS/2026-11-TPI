"""Tests del consumidor RabbitMQ adaptable para eventos de M6/M9 (RNF-10 / Etapa 5)."""
import uuid

from sqlalchemy import select

from app.core.rabbitmq_consumer import normalizar_evento_m6, procesar_evento_m6
from app.models.pagos import PagoContrato
from app.models.tarifas import TarifaFinal


def test_procesar_evento_trip_completed_formato_m6_convierte_segundos_y_deduplica(
    db_session,
):
    viaje_id = str(uuid.uuid4())
    cliente_id = str(uuid.uuid4())
    driver_id = str(uuid.uuid4())
    event_id = str(uuid.uuid4())

    # Formato exacto de FRRe-DS/2026-TPI/contratos/m6_viajes/openapi.yml
    evento_m6 = {
        "eventId": event_id,
        "eventType": "TripCompleted",
        "correlationId": "corr-m6-100",
        "payload": {
            "tripId": viaje_id,
            "clientId": cliente_id,
            "driverId": driver_id,
            "vehicleType": "AUTO",
            "paymentMethod": "efectivo",
            "closure": {
                "distanceKm": 10.0,
                "durationSeconds": 1200,  # 20 minutos -> 500 + 1500 + 1000 = 3000
            },
        },
    }

    res1 = procesar_evento_m6(evento_m6, db_session)
    assert res1["status"] == "procesado"
    assert res1["event_type"] == "viaje.finalizado"
    assert res1["resultado"]["tarifa_final"]["desglose"]["total"] == 3000.0
    assert res1["resultado"]["pago_registrado"] is True

    # Verificar persistencia en DB
    tf = db_session.scalar(select(TarifaFinal).where(TarifaFinal.viaje_id == viaje_id))
    assert tf is not None
    pago = db_session.scalar(
        select(PagoContrato).where(PagoContrato.viaje_id == viaje_id)
    )
    assert pago is not None
    assert pago.estado == "aprobado"
    assert float(pago.monto) == 3000.0

    # Reentrega del mismo event_id -> deduplicado sin reprocesar
    res2 = procesar_evento_m6(evento_m6, db_session)
    assert res2["status"] == "duplicado"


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


def test_procesar_evento_viaje_cancelado_con_y_sin_cargo(db_session):
    # 1. Cancelación SIN cargo
    ev_sin_cargo = {
        "event_id": str(uuid.uuid4()),
        "event_type": "viaje.cancelado",
        "data": {
            "viaje_id": str(uuid.uuid4()),
            "cliente_id": str(uuid.uuid4()),
            "tipo_vehiculo": "auto",
            "aplica_cargo": False,
            "motivo": "Cancelación temprana sin penalidad",
        },
    }
    res_sin = procesar_evento_m6(ev_sin_cargo, db_session)
    assert res_sin["status"] == "procesado"
    assert res_sin["resultado"]["accion"] == "sin_cargo"

    # 2. Cancelación CON cargo (formato M6 TripCancelled)
    viaje_con_cargo = str(uuid.uuid4())
    cliente_id = str(uuid.uuid4())
    ev_con_cargo = {
        "eventId": str(uuid.uuid4()),
        "eventType": "TripCancelled",
        "payload": {
            "tripId": viaje_con_cargo,
            "clientId": cliente_id,
            "vehicleType": "AUTO",
            "penaltyApplies": True,
            "reason": "Cliente canceló luego de arribo",
        },
    }
    res_con = procesar_evento_m6(ev_con_cargo, db_session)
    assert res_con["status"] == "procesado"
    assert res_con["resultado"]["accion"] == "cargo_registrado"

    pago_cargo = db_session.scalar(
        select(PagoContrato).where(PagoContrato.viaje_id == viaje_con_cargo)
    )
    assert pago_cargo is not None
    assert pago_cargo.concepto == "cargo_cancelacion"
    assert float(pago_cargo.monto) == 400.0
    assert pago_cargo.estado == "pendiente"


def test_evento_desconocido_se_ignora_sin_error(db_session):
    res = procesar_evento_m6(
        {"event_id": str(uuid.uuid4()), "event_type": "otro.evento", "data": {}},
        db_session,
    )
    assert res["status"] == "ignorado"


def test_normalizar_evento_m6_convierte_duration_seconds():
    ev = normalizar_evento_m6(
        {
            "eventId": "ev-1",
            "eventType": "TripCompleted",
            "payload": {
                "tripId": str(uuid.uuid4()),
                "vehicleType": "MOTO",
                "closure": {"distanceKm": 4.2, "durationSeconds": 450},
            },
        }
    )
    assert ev["event_type"] == "viaje.finalizado"
    assert ev["tipo_vehiculo"] == "moto"
    assert ev["distancia_km"] == 4.2
    assert ev["duracion_min"] == 7.5


def test_trip_completed_sin_payment_method_usa_efectivo_por_defecto_v1_1(db_session):
    viaje_id = str(uuid.uuid4())
    cliente_id = str(uuid.uuid4())
    driver_id = str(uuid.uuid4())

    evento_m6_sin_metodo = {
        "eventId": str(uuid.uuid4()),
        "eventType": "TripCompleted",
        "payload": {
            "tripId": viaje_id,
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
