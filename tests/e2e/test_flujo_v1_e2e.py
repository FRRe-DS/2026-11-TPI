"""
Prueba end-to-end (E2E) del contrato oficial `/api/v1/...` del Módulo 7.

Habla por HTTP contra la API real levantada en contenedores Docker con MySQL 8.0 real
y recorre el flujo completo definido en `FRRe-DS/2026-TPI/contratos/m7_tarifas/openapi.yml`:
1. Estimación de tarifa (`POST /api/v1/tarifas/estimaciones`)
2. Registro y consulta de tarifa final (`POST/GET /api/v1/tarifas/viajes/{viaje_id}/tarifa-final`)
3. Pago con tarjeta + idempotencia (`201`, `200` repetido, `422` cuerpo distinto)
4. Webhook de pasarela con `X-Webhook-Secret` (`401` sin secreto, `200` aprobado)
5. Consulta de movimientos y reembolso parcial (`POST /api/v1/pagos/{pago_id}/reembolsos`)
6. Cargo por cancelación (`POST /api/v1/cargos-cancelacion`)
7. Liquidación del beneficiario, transferencia y consulta de saldo (`/api/v1/liquidaciones/...`)

Solo corre si `E2E_BASE_URL` está definida (ej. `http://localhost:8000`).
"""
from datetime import date
import os
import uuid

import httpx
import pytest

BASE_URL = os.getenv("E2E_BASE_URL")
WEBHOOK_SECRET = os.getenv("WEBHOOK_PASARELA_SECRET", "")
KEYCLOAK_URL = os.getenv("E2E_KEYCLOAK_URL", "").rstrip("/")
M6_URL = os.getenv("E2E_M6_URL", "").rstrip("/")
M9_URL = os.getenv("E2E_M9_URL", "").rstrip("/")
CLIENT_ID = os.getenv("M7_CLIENT_ID", "m7-tarifas")
CLIENT_SECRET = os.getenv("M7_CLIENT_SECRET", "m7-dev-secret")

pytestmark = pytest.mark.skipif(
    not BASE_URL, reason="E2E_BASE_URL no definida: se omite la prueba E2E v1"
)


def _obtener_headers_auth() -> dict:
    if not KEYCLOAK_URL:
        return {}
    token_url = f"{KEYCLOAK_URL}/realms/ds-2026-realm/protocol/openid-connect/token"
    with httpx.Client(timeout=10.0) as kc:
        resp = kc.post(
            token_url,
            data={
                "grant_type": "client_credentials",
                "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET,
            },
        )
        resp.raise_for_status()
        return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.fixture(scope="module")
def api():
    with httpx.Client(
        base_url=BASE_URL, headers=_obtener_headers_auth(), timeout=10.0
    ) as cliente:
        yield cliente


def test_flujo_completo_contrato_v1(api):
    corr_id = f"e2e-v1-{uuid.uuid4()}"
    headers_base = {"X-Correlation-ID": corr_id}

    # 1. Salud y correlación
    r = api.get("/health", headers=headers_base)
    assert r.status_code == 200, r.text
    assert r.headers.get("X-Correlation-ID") == corr_id
    assert r.json()["status"] == "ok"

    # 2. Estimación de tarifa (tolera mayúsculas de M4/M9)
    r = api.post(
        "/api/v1/tarifas/estimaciones",
        json={"tipo_vehiculo": "AUTO", "distancia_km": 10.0, "duracion_estimada_min": 20.0},
        headers=headers_base,
    )
    assert r.status_code == 200, r.text
    estimacion = r.json()
    assert estimacion["desglose"]["total"] == 3000.0
    assert estimacion["moneda"] == "ARS"

    # 3. Tarifa final única del viaje
    viaje_id = str(uuid.uuid4())
    cliente_id = str(uuid.uuid4())
    beneficiario_id = str(uuid.uuid4())
    if M6_URL:
        with httpx.Client(
            base_url=M6_URL, headers=_obtener_headers_auth(), timeout=10.0
        ) as m6:
            r_m6 = m6.post(
                "/api/v1/viajes",
                json={
                    "viaje_id": viaje_id,
                    "cliente_id": cliente_id,
                    "beneficiario_id": beneficiario_id,
                    "tipo_vehiculo": "auto",
                },
                headers=headers_base,
            )
            assert r_m6.status_code == 201, r_m6.text

    r = api.post(
        f"/api/v1/tarifas/viajes/{viaje_id}/tarifa-final",
        json={"tipo_vehiculo": "auto", "distancia_real_km": 10.0, "duracion_real_min": 20.0},
        headers=headers_base,
    )
    assert r.status_code == 201, r.text
    assert r.headers.get("Location") == f"/api/v1/tarifas/viajes/{viaje_id}/tarifa-final"
    tarifa_final = r.json()
    assert tarifa_final["desglose"]["total"] == 3000.0

    r_get_tf = api.get(f"/api/v1/tarifas/viajes/{viaje_id}/tarifa-final", headers=headers_base)
    assert r_get_tf.status_code == 200, r_get_tf.text

    # 4. Registrar medio de pago del cliente (/api/v1/medios-pago, v1.1.0)
    r_mp = api.post(
        "/api/v1/medios-pago",
        json={
            "cliente_id": cliente_id,
            "tipo": "tarjeta",
            "token_pasarela": f"tok-e2e-{uuid.uuid4().hex[:12]}",
            "ultimos_4": "4242",
            "alias": "Visa E2E",
        },
        headers=headers_base,
    )
    assert r_mp.status_code == 201, r_mp.text
    medio_id = r_mp.json()["id"]
    assert r_mp.json()["predeterminado"] is True
    assert "token_pasarela" not in r_mp.json()
    assert r_mp.headers.get("Location") == f"/api/v1/medios-pago/{medio_id}"

    # Registrar pago sin `metodo` explícito -> v1.1.0 resuelve el predeterminado (tarjeta)
    idem_pago = f"e2e-v1-pago-{uuid.uuid4()}"
    payload_pago = {
        "viaje_id": viaje_id,
        "cliente_id": cliente_id,
        "beneficiario_id": beneficiario_id,
        "monto": 3000.0,
    }
    r_pago = api.post(
        "/api/v1/pagos",
        json=payload_pago,
        headers={**headers_base, "Idempotency-Key": idem_pago},
    )
    assert r_pago.status_code == 201, r_pago.text
    pago = r_pago.json()
    pago_id = pago["id"]
    assert pago["metodo"] == "tarjeta"
    assert pago["estado"] == "pendiente"
    assert r_pago.headers.get("Location") == f"/api/v1/pagos/{pago_id}"

    # Repetición idempotente -> 200
    r_rep = api.post(
        "/api/v1/pagos",
        json=payload_pago,
        headers={**headers_base, "Idempotency-Key": idem_pago},
    )
    assert r_rep.status_code == 200, r_rep.text
    assert r_rep.json()["id"] == pago_id

    # Misma clave con distinto cuerpo -> 422 RFC 9457
    r_422 = api.post(
        "/api/v1/pagos",
        json={**payload_pago, "monto": 9999.0},
        headers={**headers_base, "Idempotency-Key": idem_pago},
    )
    assert r_422.status_code == 422, r_422.text
    assert r_422.headers["content-type"].startswith("application/problem+json")

    # 5. Webhook de pasarela: sin secreto -> 401; con secreto -> aprobado
    payload_wh = {
        "referencia_externa": f"ext-{uuid.uuid4()}",
        "pago_id": pago_id,
        "estado": "aprobado",
    }
    r_wh_sin_sec = api.post("/api/v1/pagos/webhooks/pasarela", json=payload_wh)
    assert r_wh_sin_sec.status_code == 401

    if WEBHOOK_SECRET:
        r_wh = api.post(
            "/api/v1/pagos/webhooks/pasarela",
            json=payload_wh,
            headers={**headers_base, "X-Webhook-Secret": WEBHOOK_SECRET},
        )
        assert r_wh.status_code == 200, r_wh.text
        assert r_wh.json()["estado"] == "aprobado"

        # 6. Movimientos y reembolso parcial de 500
        r_mov = api.get(f"/api/v1/pagos/{pago_id}/movimientos", headers=headers_base)
        assert r_mov.status_code == 200, r_mov.text
        assert r_mov.json()["total_elementos"] >= 2

        r_reemb = api.post(
            f"/api/v1/pagos/{pago_id}/reembolsos",
            json={"monto": 500.0, "motivo": "Ajuste E2E v1"},
            headers={**headers_base, "Idempotency-Key": f"e2e-v1-reemb-{uuid.uuid4()}"},
        )
        assert r_reemb.status_code == 201, r_reemb.text
        assert r_reemb.json()["monto"] == 500.0

        # 7. Liquidación + transferencia + saldo
        hoy = date.today().isoformat()
        r_liq = api.post(
            "/api/v1/liquidaciones",
            json={
                "beneficiario_id": beneficiario_id,
                "periodo_desde": hoy,
                "periodo_hasta": hoy,
            },
            headers=headers_base,
        )
        assert r_liq.status_code == 201, r_liq.text
        liq = r_liq.json()
        liq_id = liq["id"]
        # 3000 - 500 reembolsado = 2500 bruto, 20% comision = 500, neto = 2000
        assert liq["monto_bruto"] == 2500.0
        assert liq["monto_neto"] == 2000.0

        r_tr = api.post(
            f"/api/v1/liquidaciones/{liq_id}/transferencia",
            json={"referencia_transferencia": f"TRF-E2E-{uuid.uuid4().hex[:8]}"},
            headers=headers_base,
        )
        assert r_tr.status_code == 200, r_tr.text
        assert r_tr.json()["estado"] == "transferida"

        r_saldo = api.get(
            f"/api/v1/liquidaciones/saldos/{beneficiario_id}",
            headers=headers_base,
        )
        assert r_saldo.status_code == 200, r_saldo.text
        assert r_saldo.json()["total_transferido"] == 2000.0

    # 8. Cargo por cancelación de reserva
    reserva_id = str(uuid.uuid4())
    if M9_URL:
        with httpx.Client(
            base_url=M9_URL, headers=_obtener_headers_auth(), timeout=10.0
        ) as m9:
            r_m9 = m9.post(
                "/api/v1/reservas",
                json={
                    "reserva_id": reserva_id,
                    "cliente_id": cliente_id,
                    "tipo_vehiculo": "auto",
                },
                headers=headers_base,
            )
            assert r_m9.status_code == 201, r_m9.text

    r_cargo = api.post(
        "/api/v1/cargos-cancelacion",
        json={
            "reserva_id": reserva_id,
            "cliente_id": cliente_id,
            "tipo_vehiculo": "auto",
            "metodo": "tarjeta",
            "motivo": "Cancelación E2E v1",
        },
        headers={**headers_base, "Idempotency-Key": f"e2e-v1-cargo-{uuid.uuid4()}"},
    )
    assert r_cargo.status_code == 201, r_cargo.text
    assert r_cargo.json()["concepto"] == "cargo_cancelacion"
    assert r_cargo.json()["monto"] == 400.0

    # 9. Baja lógica del medio de pago (204)
    r_del_mp = api.delete(f"/api/v1/medios-pago/{medio_id}", headers=headers_base)
    assert r_del_mp.status_code == 204, r_del_mp.text
