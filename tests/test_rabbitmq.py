from unittest.mock import MagicMock, patch
import uuid
from pika.exceptions import AMQPConnectionError

from app.core.rabbitmq import (
    crear_envelope,
    limpiar_eventos_en_memoria,
    obtener_eventos_en_memoria,
    publicar_evento,
    verificar_rabbitmq_salud,
)


def test_crear_envelope_cumple_catalogo():
    payload = {"monto": 3500.0, "estado": "capturado"}
    envelope = crear_envelope(
        event_type="pago.capturado",
        data=payload,
        correlation_id="req-test-123",
        idempotency_key="idemp-test-456",
    )

    assert uuid.UUID(envelope["event_id"])
    assert envelope["event_type"] == "pago.capturado"
    assert envelope["event_version"] == "1.0"
    assert envelope["source"] == "m7-tarifas-pagos-liquidaciones"
    assert envelope["correlation_id"] == "req-test-123"
    assert envelope["idempotency_key"] == "idemp-test-456"
    assert envelope["data"] == payload
    assert envelope["occurred_at"].endswith("Z")


def test_emision_evento_en_autorizar_pago(client):
    limpiar_eventos_en_memoria()
    viaje_id = f"viaje-mq-{uuid.uuid4()}"
    idemp_key = f"auth-mq-{uuid.uuid4()}"

    res = client.post(
        "/pagos/autorizar",
        json={
            "viaje_id": viaje_id,
            "cliente_id": str(uuid.uuid4()),
            "tipo_vehiculo": "auto",
            "monto_estimado": 2500.0,
            "idempotency_key": idemp_key,
        },
    )
    assert res.status_code == 200

    eventos = [e for e in obtener_eventos_en_memoria() if e["event_type"] == "pago.autorizado"]
    assert len(eventos) >= 1
    ev = eventos[-1]
    assert ev["data"]["viaje_id"] == viaje_id
    assert ev["data"]["monto_estimado"] == 2500.0
    assert ev["data"]["estado"] == "autorizado"
    assert ev["idempotency_key"] == idemp_key


def test_emision_evento_en_capturar_pago(client):
    limpiar_eventos_en_memoria()
    viaje_id = f"viaje-cap-mq-{uuid.uuid4()}"
    auth_res = client.post(
        "/pagos/autorizar",
        json={
            "viaje_id": viaje_id,
            "cliente_id": str(uuid.uuid4()),
            "tipo_vehiculo": "moto",
            "monto_estimado": 1800.0,
            "idempotency_key": f"auth-{uuid.uuid4()}",
        },
    )
    pago_id = auth_res.json()["pago"]["id"]

    idemp_cap = f"cap-mq-{uuid.uuid4()}"
    res_cap = client.post(
        "/pagos/capturar",
        json={"pago_id": pago_id, "monto_final": 2000.0, "idempotency_key": idemp_cap},
    )
    assert res_cap.status_code == 200

    eventos = [e for e in obtener_eventos_en_memoria() if e["event_type"] == "pago.capturado"]
    assert len(eventos) >= 1
    ev = eventos[-1]
    assert ev["data"]["pago_id"] == pago_id
    assert ev["data"]["monto_final"] == 2000.0
    assert ev["data"]["estado"] == "capturado"


def test_emision_evento_en_liquidacion(client):
    limpiar_eventos_en_memoria()
    conductor_id = str(uuid.uuid4())
    idemp_key = f"liq-mq-{uuid.uuid4()}"

    res = client.post(
        "/liquidaciones",
        json={
            "conductor_id": conductor_id,
            "desde": "2026-11-01 00:00:00",
            "hasta": "2026-11-05 23:59:59",
            "cantidad_viajes": 3,
            "bruto": 8000.0,
            "comision": 1200.0,
            "neto": 6800.0,
            "idempotency_key": idemp_key,
        },
    )
    assert res.status_code == 200

    eventos = [e for e in obtener_eventos_en_memoria() if e["event_type"] == "liquidacion.generada"]
    assert len(eventos) >= 1
    ev = eventos[-1]
    assert ev["data"]["conductor_id"] == conductor_id
    assert ev["data"]["neto"] == 6800.0


def test_degradacion_elegante_cuando_broker_no_disponible():
    with patch("pika.BlockingConnection", side_effect=AMQPConnectionError("Broker offline")):
        # Publicar no debe arrojar excepción
        resultado = publicar_evento(
            event_type="pago.capturado",
            data={"pago_id": "test-123", "monto": 1000.0},
        )
        assert resultado is False

        # El healthcheck reporta False sin propagar excepción
        assert verificar_rabbitmq_salud() is False
