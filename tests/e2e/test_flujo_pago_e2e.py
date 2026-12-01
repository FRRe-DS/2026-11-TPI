"""
Prueba end-to-end (E2E) del Módulo 7.

A diferencia de los tests unitarios (que usan TestClient y SQLite en memoria), esta prueba
le habla por HTTP a la API real levantada en contenedores, con MySQL real y el esquema de
init-db/. Recorre el flujo funcional completo de un viaje: tarifa -> medio de pago ->
autorización -> captura -> historial -> reintegro -> liquidación del conductor.

Solo corre si está definida la variable E2E_BASE_URL (por ejemplo http://localhost:8000).
Sin esa variable se omite, así `pytest` normal sigue funcionando sin contenedores.
"""
import os
import uuid

import httpx
import pytest

BASE_URL = os.getenv("E2E_BASE_URL")
KEYCLOAK_URL = os.getenv("E2E_KEYCLOAK_URL", "").rstrip("/")
CLIENT_ID = os.getenv("M7_CLIENT_ID", "m7-tarifas")
CLIENT_SECRET = os.getenv("M7_CLIENT_SECRET", "m7-dev-secret")

pytestmark = pytest.mark.skipif(
    not BASE_URL, reason="E2E_BASE_URL no definida: se omite la prueba E2E"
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


def test_flujo_completo_de_un_viaje(api):
    # 1. La API está viva y conectada a MySQL
    r = api.get("/health")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ok"

    # 2. Estimar la tarifa del viaje (lee los parámetros cargados por init-db en MySQL)
    r = api.post(
        "/tarifas/estimar",
        json={"tipo_vehiculo": "auto", "distancia_km": 10.0, "tiempo_min": 20.0},
    )
    assert r.status_code == 200, r.text
    estimacion = r.json()
    assert estimacion["total"] == 3000.0  # 500 + 150*10 + 50*20

    # 3. Registrar un medio de pago para el cliente
    cliente_id = str(uuid.uuid4())
    r = api.post(
        "/pagos/medios",
        json={
            "cliente_id": cliente_id,
            "tipo": "tarjeta",
            "alias": "Visa E2E",
            "ultimos4": "4242",
            "predeterminado": True,
        },
    )
    assert r.status_code == 200, r.text
    medio_id = r.json()["id"]

    r = api.get(f"/pagos/medios/{cliente_id}")
    assert r.status_code == 200, r.text
    assert [m["id"] for m in r.json()] == [medio_id]

    # 4. Autorizar el pago del viaje
    viaje_id = f"viaje-e2e-{uuid.uuid4()}"
    conductor_id = str(uuid.uuid4())
    autorizacion = {
        "viaje_id": viaje_id,
        "cliente_id": cliente_id,
        "conductor_id": conductor_id,
        "medio_pago_id": medio_id,
        "tipo_vehiculo": "auto",
        "monto_estimado": estimacion["total"],
        "comision_pct": 15.0,
        "idempotency_key": f"e2e-auth-{uuid.uuid4()}",
    }
    r = api.post("/pagos/autorizar", json=autorizacion)
    assert r.status_code == 200, r.text
    pago = r.json()["pago"]
    assert pago["estado"] == "autorizado"
    pago_id = pago["id"]

    # 5. Idempotencia: repetir la misma autorización no crea un segundo pago
    r = api.post("/pagos/autorizar", json=autorizacion)
    assert r.status_code == 200, r.text
    assert r.json()["mensaje"] == "Operación ya procesada"
    assert r.json()["pago"]["id"] == pago_id

    # 6. Capturar el pago al finalizar el viaje
    r = api.post(
        "/pagos/capturar",
        json={
            "pago_id": pago_id,
            "monto_final": 3200.0,
            "idempotency_key": f"e2e-cap-{uuid.uuid4()}",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["pago"]["estado"] == "capturado"

    # 7. Consultar el pago y su historial financiero
    r = api.get(f"/pagos/{viaje_id}")
    assert r.status_code == 200, r.text
    assert r.json()["id"] == pago_id

    r = api.get(f"/pagos/{viaje_id}/historial")
    assert r.status_code == 200, r.text
    tipos = [op["tipo"] for op in r.json()]
    assert "autorizacion" in tipos and "captura" in tipos

    # 8. Reintegro parcial
    r = api.post(
        "/pagos/reintegrar",
        json={
            "pago_id": pago_id,
            "monto": 500.0,
            "motivo": "Ajuste E2E",
            "idempotency_key": f"e2e-reint-{uuid.uuid4()}",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["pago"]["estado"] == "reintegrado_parcial"

    # 9. Liquidación del conductor
    r = api.post(
        "/liquidaciones",
        json={
            "conductor_id": conductor_id,
            "desde": "2026-10-01 00:00:00",
            "hasta": "2026-10-15 23:59:59",
            "cantidad_viajes": 1,
            "bruto": 3200.0,
            "comision": 480.0,
            "neto": 2720.0,
            "idempotency_key": f"e2e-liq-{uuid.uuid4()}",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["liquidacion"]["conductor_id"] == conductor_id

    r = api.get(f"/liquidaciones/{conductor_id}")
    assert r.status_code == 200, r.text
    assert len(r.json()) >= 1