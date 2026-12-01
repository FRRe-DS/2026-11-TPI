"""
Pruebas unitarias de los clientes resilientes del consorcio (RNF-07 / RNF-13):
- TokenServicioM1 (caché y renovación de tokens M2M en Keycloak).
- UbicacionM4Client, ViajesM6Client, ReservasM9Client, NotificacionesM8Client.
- Integración de coordenadas de M4 + caché Redis en POST /api/v1/tarifas/estimaciones.
"""
import uuid

import httpx

from app.clients import consorcio as consorcio_mod
from app.clients.consorcio import (
    NotificacionesM8Client,
    ReservasM9Client,
    TokenServicioM1,
    UbicacionM4Client,
    ViajesM6Client,
)
from app.services import pagos_v1, tarifas_v1


def test_token_servicio_m1_cachea_y_renueva():
    llamadas = {"n": 0}
    reloj_val = {"t": 100.0}

    def handler(request: httpx.Request) -> httpx.Response:
        llamadas["n"] += 1
        return httpx.Response(
            200,
            json={
                "access_token": f"tok-m2m-{llamadas['n']}",
                "expires_in": 60,
            },
        )

    provider = TokenServicioM1(
        token_url="http://keycloak.test/token",
        client_id="m7-tarifas",
        client_secret="sec-test",
        transport=httpx.MockTransport(handler),
        reloj=lambda: reloj_val["t"],
    )

    t1 = provider.obtener_token()
    t2 = provider.obtener_token()
    assert t1 == "tok-m2m-1"
    assert t2 == "tok-m2m-1"
    assert llamadas["n"] == 1

    # Avanzar reloj cerca del vencimiento (60s - 15s margen = 45s)
    reloj_val["t"] = 150.0
    t3 = provider.obtener_token()
    assert t3 == "tok-m2m-2"
    assert llamadas["n"] == 2


def test_clientes_consorcio_propagan_bearer_y_mapean_404():
    recibidos = []

    def token_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"access_token": "jwt-m7", "expires_in": 120})

    provider = TokenServicioM1(
        token_url="http://keycloak.test/token",
        client_id="m7-tarifas",
        client_secret="sec-test",
        transport=httpx.MockTransport(token_handler),
    )

    def peer_handler(request: httpx.Request) -> httpx.Response:
        recibidos.append((request.url.path, request.headers.get("Authorization")))
        if request.url.path == "/api/v1/rutas/estimacion":
            return httpx.Response(200, json={"distancia_km": 6.5, "duracion_min": 14.0})
        if request.url.path.endswith("/inexistente"):
            return httpx.Response(404, json={"detail": "not found"})
        if request.url.path.startswith("/api/v1/comprobantes/pagos/"):
            return httpx.Response(200, json={"pago_id": "p1", "estado": "emitido"})
        return httpx.Response(200, json={"id": "ok", "estado": "activo"})

    transport = httpx.MockTransport(peer_handler)
    m4 = UbicacionM4Client(
        base_url="http://m4.test", token_provider=provider, transport=transport, esperar=lambda _: None
    )
    m6 = ViajesM6Client(
        base_url="http://m6.test", token_provider=provider, transport=transport, esperar=lambda _: None
    )
    m8 = NotificacionesM8Client(
        base_url="http://m8.test", token_provider=provider, transport=transport, esperar=lambda _: None
    )
    m9 = ReservasM9Client(
        base_url="http://m9.test", token_provider=provider, transport=transport, esperar=lambda _: None
    )

    ruta = m4.estimar_ruta(-27.45, -58.98, -27.47, -58.99, "auto")
    viaje_res = m6.obtener_viaje("v-1")
    reserva_res = m9.obtener_reserva("r-1")
    comp_res = m8.obtener_comprobante_por_pago("p1")
    assert ruta == {"distancia_km": 6.5, "duracion_min": 14.0}
    assert viaje_res["id"] == "ok"
    assert reserva_res["id"] == "ok"
    assert comp_res["estado"] == "emitido"
    assert all(auth == "Bearer jwt-m7" for _, auth in recibidos)

    # 404 externo se traduce a ProblemaDominioError 422
    from app.core.errors import ProblemaDominioError

    try:
        m9.obtener_reserva("inexistente")
        assert False, "Debió lanzar ProblemaDominioError"
    except ProblemaDominioError as exc:
        assert exc.status == 422


def test_estimar_tarifa_v1_consulta_m4_y_cachea_en_redis(client, monkeypatch):
    llamadas_m4 = {"n": 0}

    def handler_m4(request: httpx.Request) -> httpx.Response:
        llamadas_m4["n"] += 1
        return httpx.Response(200, json={"distancia_km": 10.0, "duracion_min": 20.0})

    mock_m4 = UbicacionM4Client(
        base_url="http://m4.local",
        transport=httpx.MockTransport(handler_m4),
        esperar=lambda _: None,
    )
    monkeypatch.setattr(tarifas_v1, "ubicacion_m4_client", mock_m4)

    payload = {
        "tipo_vehiculo": "auto",
        "origen_lat": -27.4514,
        "origen_lng": -58.9867,
        "destino_lat": -27.4692,
        "destino_lng": -58.9912,
    }

    r1 = client.post("/api/v1/tarifas/estimaciones", json=payload)
    assert r1.status_code == 200, r1.text
    assert r1.json()["desglose"]["total"] == 3000.0
    assert llamadas_m4["n"] == 1

    # Segunda llamada con las mismas coordenadas usa la caché Redis sin golpear M4
    r2 = client.post("/api/v1/tarifas/estimaciones", json=payload)
    assert r2.status_code == 200, r2.text
    assert r2.json()["desglose"]["total"] == 3000.0
    assert llamadas_m4["n"] == 1


def test_cargo_cancelacion_valida_reserva_en_m9_cuando_habilitado(client, monkeypatch):
    reserva_valida = str(uuid.uuid4())
    reserva_inexistente = str(uuid.uuid4())

    def handler_m9(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(reserva_valida):
            return httpx.Response(200, json={"id": reserva_valida, "estado": "cancelada"})
        return httpx.Response(404, json={"detail": "no existe"})

    mock_m9 = ReservasM9Client(
        base_url="http://m9.local",
        transport=httpx.MockTransport(handler_m9),
        esperar=lambda _: None,
    )
    monkeypatch.setattr(pagos_v1, "reservas_m9_client", mock_m9)
    monkeypatch.setattr(consorcio_mod, "reservas_m9_client", mock_m9)

    cliente_id = str(uuid.uuid4())
    r_422 = client.post(
        "/api/v1/cargos-cancelacion",
        json={
            "reserva_id": reserva_inexistente,
            "cliente_id": cliente_id,
            "tipo_vehiculo": "auto",
            "motivo": "Cancelación tardía",
        },
        headers={"Idempotency-Key": f"idem-{uuid.uuid4()}"},
    )
    assert r_422.status_code == 422

    r_ok = client.post(
        "/api/v1/cargos-cancelacion",
        json={
            "reserva_id": reserva_valida,
            "cliente_id": cliente_id,
            "tipo_vehiculo": "auto",
            "motivo": "Cancelación tardía",
        },
        headers={"Idempotency-Key": f"idem-{uuid.uuid4()}"},
    )
    assert r_ok.status_code == 201, r_ok.text
