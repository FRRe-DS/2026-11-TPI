"""Tests unitarios para el dominio Pagos, Webhook, Cancelaciones y Reembolsos /api/v1/... (Etapa 3)."""
import uuid

from app.core.config import settings
from app.core.rabbitmq import obtener_eventos_en_memoria


def _crear_tarifa_final(client, viaje_id: str, total_esperado: float = 3000.0):
    res = client.post(
        f"/api/v1/tarifas/viajes/{viaje_id}/tarifa-final",
        json={
            "tipo_vehiculo": "auto",
            "distancia_real_km": 10.0,
            "duracion_real_min": 20.0,
        },
    )
    assert res.status_code == 201
    assert res.json()["desglose"]["total"] == total_esperado


def test_pago_efectivo_idempotencia_200_y_422_cuerpo_distinto(client):
    viaje_id = str(uuid.uuid4())
    cliente_id = str(uuid.uuid4())
    beneficiario_id = str(uuid.uuid4())
    _crear_tarifa_final(client, viaje_id)

    payload = {
        "viaje_id": viaje_id,
        "cliente_id": cliente_id,
        "beneficiario_id": beneficiario_id,
        "monto": 3000.0,
        "metodo": "efectivo",
    }
    res1 = client.post(
        "/api/v1/pagos",
        json=payload,
        headers={"Idempotency-Key": "idem-pago-ef-1"},
    )
    assert res1.status_code == 201
    pago = res1.json()
    assert pago["estado"] == "aprobado"
    assert res1.headers["Location"] == f"/api/v1/pagos/{pago['id']}"

    # Evento RabbitMQ emitido
    eventos = obtener_eventos_en_memoria()
    assert any(e["event_type"] == "pago.aprobado" for e in eventos)

    # Reintento con misma clave y mismo cuerpo -> 200
    res2 = client.post(
        "/api/v1/pagos",
        json=payload,
        headers={"Idempotency-Key": "idem-pago-ef-1"},
    )
    assert res2.status_code == 200
    assert res2.json()["id"] == pago["id"]

    # Reintento con misma clave y cuerpo distinto -> 422
    payload_distinto = {**payload, "monto": 9999.0}
    res3 = client.post(
        "/api/v1/pagos",
        json=payload_distinto,
        headers={"Idempotency-Key": "idem-pago-ef-1"},
    )
    assert res3.status_code == 422
    assert res3.json()["type"] == "/errores/idempotency-key-reusada"


def test_pago_monto_distinto_tarifa_final_422_y_duplicado_409(client):
    viaje_id = str(uuid.uuid4())
    cliente_id = str(uuid.uuid4())
    beneficiario_id = str(uuid.uuid4())
    _crear_tarifa_final(client, viaje_id)

    # Monto incorrecto -> 422
    res_bad = client.post(
        "/api/v1/pagos",
        json={
            "viaje_id": viaje_id,
            "cliente_id": cliente_id,
            "beneficiario_id": beneficiario_id,
            "monto": 1500.0,
            "metodo": "efectivo",
        },
        headers={"Idempotency-Key": "idem-bad-monto"},
    )
    assert res_bad.status_code == 422
    assert res_bad.json()["type"] == "/errores/monto-invalido"

    # Pago válido
    res_ok = client.post(
        "/api/v1/pagos",
        json={
            "viaje_id": viaje_id,
            "cliente_id": cliente_id,
            "beneficiario_id": beneficiario_id,
            "monto": 3000.0,
            "metodo": "efectivo",
        },
        headers={"Idempotency-Key": "idem-ok-1"},
    )
    assert res_ok.status_code == 201

    # Segundo pago con otra clave para el mismo viaje -> 409
    res_dup = client.post(
        "/api/v1/pagos",
        json={
            "viaje_id": viaje_id,
            "cliente_id": cliente_id,
            "beneficiario_id": beneficiario_id,
            "monto": 3000.0,
            "metodo": "efectivo",
        },
        headers={"Idempotency-Key": "idem-ok-2"},
    )
    assert res_dup.status_code == 409


def test_pago_tarjeta_webhook_secreto_401_y_aprobacion(client, monkeypatch):
    monkeypatch.setattr(settings, "WEBHOOK_PASARELA_SECRET", "webhook-secret-test")

    viaje_id = str(uuid.uuid4())
    cliente_id = str(uuid.uuid4())
    beneficiario_id = str(uuid.uuid4())
    _crear_tarifa_final(client, viaje_id)

    res_pago = client.post(
        "/api/v1/pagos",
        json={
            "viaje_id": viaje_id,
            "cliente_id": cliente_id,
            "beneficiario_id": beneficiario_id,
            "monto": 3000.0,
            "metodo": "tarjeta",
        },
        headers={"Idempotency-Key": "idem-tarjeta-1"},
    )
    assert res_pago.status_code == 201
    pago_id = res_pago.json()["id"]
    assert res_pago.json()["estado"] == "pendiente"

    # Webhook sin secreto -> 401
    res_401 = client.post(
        "/api/v1/pagos/webhooks/pasarela",
        json={"referencia_externa": "ext-123", "pago_id": pago_id, "estado": "aprobado"},
    )
    assert res_401.status_code == 401

    # Webhook con secreto válido -> aprobado
    res_wh = client.post(
        "/api/v1/pagos/webhooks/pasarela",
        json={"referencia_externa": "ext-123", "pago_id": pago_id, "estado": "aprobado"},
        headers={"X-Webhook-Secret": "webhook-secret-test"},
    )
    assert res_wh.status_code == 200
    assert res_wh.json()["estado"] == "aprobado"
    assert res_wh.json()["referencia_externa"] == "ext-123"

    # Consultar listado, detalle y movimientos
    res_list = client.get(f"/api/v1/pagos?cliente_id={cliente_id}")
    assert res_list.status_code == 200
    assert res_list.json()["total_elementos"] == 1

    res_det = client.get(f"/api/v1/pagos/{pago_id}")
    assert res_det.status_code == 200

    res_movs = client.get(f"/api/v1/pagos/{pago_id}/movimientos")
    assert res_movs.status_code == 200
    assert res_movs.json()["total_elementos"] == 2
    tipos = [m["tipo"] for m in res_movs.json()["items"]]
    assert tipos == ["registro", "aprobacion"]


def test_cargo_cancelacion_y_prohibicion_efectivo(client):
    reserva_id = str(uuid.uuid4())
    cliente_id = str(uuid.uuid4())

    # Efectivo no permitido en cargos-cancelacion -> 422
    res_ef = client.post(
        "/api/v1/cargos-cancelacion",
        json={
            "reserva_id": reserva_id,
            "cliente_id": cliente_id,
            "tipo_vehiculo": "auto",
            "metodo": "efectivo",
            "motivo": "Cancelación tardía",
        },
        headers={"Idempotency-Key": reserva_id},
    )
    assert res_ef.status_code == 422

    # Tarjeta -> 201 pendiente por el cargo fijo de auto (400.0)
    res_ok = client.post(
        "/api/v1/cargos-cancelacion",
        json={
            "reserva_id": reserva_id,
            "cliente_id": cliente_id,
            "tipo_vehiculo": "auto",
            "metodo": "tarjeta",
            "motivo": "Cancelación < 60 min",
        },
        headers={"Idempotency-Key": f"cargo-{reserva_id}"},
    )
    assert res_ok.status_code == 201
    cargo = res_ok.json()
    assert cargo["concepto"] == "cargo_cancelacion"
    assert cargo["monto"] == 400.0
    assert cargo["estado"] == "pendiente"
    assert res_ok.headers["Location"] == f"/api/v1/pagos/{cargo['id']}"

    # Segundo cargo con distinta clave para la misma reserva -> 409
    res_dup = client.post(
        "/api/v1/cargos-cancelacion",
        json={
            "reserva_id": reserva_id,
            "cliente_id": cliente_id,
            "tipo_vehiculo": "auto",
            "metodo": "tarjeta",
            "motivo": "Otro intento",
        },
        headers={"Idempotency-Key": f"cargo-2-{reserva_id}"},
    )
    assert res_dup.status_code == 409


def test_reembolsos_parcial_total_y_exceso_422(client):
    viaje_id = str(uuid.uuid4())
    cliente_id = str(uuid.uuid4())
    beneficiario_id = str(uuid.uuid4())
    _crear_tarifa_final(client, viaje_id)

    res_pago = client.post(
        "/api/v1/pagos",
        json={
            "viaje_id": viaje_id,
            "cliente_id": cliente_id,
            "beneficiario_id": beneficiario_id,
            "monto": 3000.0,
            "metodo": "efectivo",
        },
        headers={"Idempotency-Key": "idem-reemb-pago"},
    )
    pago_id = res_pago.json()["id"]

    # Reembolso parcial de 1000
    res_r1 = client.post(
        f"/api/v1/pagos/{pago_id}/reembolsos",
        json={"monto": 1000.0, "motivo": "Ajuste parcial"},
        headers={"Idempotency-Key": "idem-reemb-1"},
    )
    assert res_r1.status_code == 201
    assert res_r1.json()["monto"] == 1000.0
    assert res_r1.headers["Location"] == f"/api/v1/pagos/{pago_id}/reembolsos"

    # Verificar estado reembolsado_parcial
    assert client.get(f"/api/v1/pagos/{pago_id}").json()["estado"] == "reembolsado_parcial"

    # Reembolso mayor al saldo restante (2000) -> 422
    res_exceso = client.post(
        f"/api/v1/pagos/{pago_id}/reembolsos",
        json={"monto": 2500.0, "motivo": "Excede saldo"},
        headers={"Idempotency-Key": "idem-reemb-exceso"},
    )
    assert res_exceso.status_code == 422

    # Reembolso total sin monto -> reembolsa los 2000 restantes
    res_r2 = client.post(
        f"/api/v1/pagos/{pago_id}/reembolsos",
        json={"motivo": "Devolución restante"},
        headers={"Idempotency-Key": "idem-reemb-2"},
    )
    assert res_r2.status_code == 201
    assert res_r2.json()["monto"] == 2000.0
    assert client.get(f"/api/v1/pagos/{pago_id}").json()["estado"] == "reembolsado"

    # Listar reembolsos paginados
    res_list = client.get(f"/api/v1/pagos/{pago_id}/reembolsos")
    assert res_list.status_code == 200
    assert res_list.json()["total_elementos"] == 2
