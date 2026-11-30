"""Tests de resiliencia activa: timeouts, reintentos con backoff y Circuit Breaker (RNF-13)."""
import uuid

import httpx
import pytest
from sqlalchemy import select

from app.clients.pasarela import PasarelaPagoClient
from app.core.resiliencia import (
    CircuitBreaker,
    ClienteHttpResiliente,
    DependenciaNoDisponibleError,
    EstadoCircuito,
)
from app.models import Pago
from app.services import pagos as pagos_service


def test_reintentos_con_backoff_exponencial_y_recuperacion():
    intentos = {"count": 0}
    claves_recibidas = []
    esperas = []

    def handler(request: httpx.Request) -> httpx.Response:
        intentos["count"] += 1
        claves_recibidas.append(request.headers.get("Idempotency-Key"))
        if intentos["count"] == 1:
            return httpx.Response(503, json={"error": "temporal"})
        if intentos["count"] == 2:
            raise httpx.ReadTimeout("timeout simulado", request=request)
        return httpx.Response(200, json={"estado": "aprobado"})

    cb = CircuitBreaker(nombre="pasarela", umbral_fallos=3, tiempo_reset_segundos=15.0)
    cliente = ClienteHttpResiliente(
        nombre="pasarela",
        base_url="http://pasarela.local",
        timeout_segundos=1.0,
        max_reintentos=3,
        backoff_base_segundos=0.2,
        circuit_breaker=cb,
        transport=httpx.MockTransport(handler),
        esperar=esperas.append,
    )

    resp = cliente.solicitar(
        "POST",
        "/autorizaciones",
        json_body={"monto": 1000},
        idempotency_key="idem-reintento-1",
    )

    assert resp.status_code == 200
    assert intentos["count"] == 3
    assert esperas == [0.2, 0.4]
    assert claves_recibidas == [
        "idem-reintento-1",
        "idem-reintento-1",
        "idem-reintento-1",
    ]
    assert cb.estado == EstadoCircuito.CLOSED
    assert cb.fallos_consecutivos == 0


def test_timeout_agotado_lanza_dependencia_no_disponible():
    intentos = {"count": 0}
    esperas = []

    def handler(request: httpx.Request) -> httpx.Response:
        intentos["count"] += 1
        raise httpx.ReadTimeout("sin respuesta", request=request)

    cb = CircuitBreaker(nombre="pasarela", umbral_fallos=5, tiempo_reset_segundos=20.0)
    cliente = ClienteHttpResiliente(
        nombre="pasarela",
        base_url="http://pasarela.local",
        timeout_segundos=0.5,
        max_reintentos=2,
        backoff_base_segundos=0.1,
        circuit_breaker=cb,
        transport=httpx.MockTransport(handler),
        esperar=esperas.append,
    )

    with pytest.raises(DependenciaNoDisponibleError) as exc_info:
        cliente.solicitar("POST", "/autorizaciones", json_body={"monto": 500})

    assert intentos["count"] == 2
    assert esperas == [0.1]
    assert exc_info.value.status == 503
    assert exc_info.value.retry_after >= 1
    assert "Timeout" in exc_info.value.detail
    assert cb.fallos_consecutivos == 1


def test_errores_cliente_4xx_no_reintentan_ni_abren_circuito():
    intentos = {"count": 0}
    esperas = []

    def handler(_request: httpx.Request) -> httpx.Response:
        intentos["count"] += 1
        return httpx.Response(400, json={"error": "tarjeta invalida"})

    cb = CircuitBreaker(nombre="pasarela", umbral_fallos=2, tiempo_reset_segundos=10.0)
    cliente = ClienteHttpResiliente(
        nombre="pasarela",
        base_url="http://pasarela.local",
        max_reintentos=3,
        backoff_base_segundos=0.2,
        circuit_breaker=cb,
        transport=httpx.MockTransport(handler),
        esperar=esperas.append,
    )

    resp = cliente.solicitar("POST", "/autorizaciones", json_body={"monto": 500})

    assert resp.status_code == 400
    assert intentos["count"] == 1
    assert esperas == []
    assert cb.estado == EstadoCircuito.CLOSED
    assert cb.fallos_consecutivos == 0


def test_circuit_breaker_ciclo_completo_closed_open_half_open_closed():
    tiempo_actual = {"ahora": 100.0}
    llamadas_red = {"count": 0}
    responder_ok = {"valor": False}

    def handler(_request: httpx.Request) -> httpx.Response:
        llamadas_red["count"] += 1
        if responder_ok["valor"]:
            return httpx.Response(200, json={"estado": "aprobado"})
        return httpx.Response(503, json={"error": "caido"})

    cb = CircuitBreaker(
        nombre="pasarela",
        umbral_fallos=2,
        tiempo_reset_segundos=10.0,
        reloj=lambda: tiempo_actual["ahora"],
    )
    cliente = ClienteHttpResiliente(
        nombre="pasarela",
        base_url="http://pasarela.local",
        max_reintentos=1,
        backoff_base_segundos=0.0,
        circuit_breaker=cb,
        transport=httpx.MockTransport(handler),
        esperar=lambda _: None,
    )

    # 2 fallos consecutivos -> abre el circuito
    for _ in range(2):
        with pytest.raises(DependenciaNoDisponibleError):
            cliente.solicitar("POST", "/autorizaciones")

    assert cb.estado == EstadoCircuito.OPEN
    assert llamadas_red["count"] == 2

    # Mientras está OPEN, falla rápido (fail-fast) SIN tocar la red
    with pytest.raises(DependenciaNoDisponibleError) as exc_open:
        cliente.solicitar("POST", "/autorizaciones")
    assert llamadas_red["count"] == 2
    assert exc_open.value.retry_after == 10

    # Avanza el reloj -> pasa a HALF_OPEN y al responder 200 vuelve a CLOSED
    tiempo_actual["ahora"] += 10.0
    assert cb.estado == EstadoCircuito.HALF_OPEN

    responder_ok["valor"] = True
    resp = cliente.solicitar("POST", "/autorizaciones")
    assert resp.status_code == 200
    assert llamadas_red["count"] == 3
    assert cb.estado == EstadoCircuito.CLOSED
    assert cb.fallos_consecutivos == 0


def test_circuit_breaker_reabre_si_falla_en_half_open():
    tiempo_actual = {"ahora": 50.0}
    cb = CircuitBreaker(
        nombre="pasarela",
        umbral_fallos=1,
        tiempo_reset_segundos=15.0,
        reloj=lambda: tiempo_actual["ahora"],
    )
    cliente = ClienteHttpResiliente(
        nombre="pasarela",
        base_url="http://pasarela.local",
        max_reintentos=1,
        backoff_base_segundos=0.0,
        circuit_breaker=cb,
        transport=httpx.MockTransport(lambda _: httpx.Response(502)),
        esperar=lambda _: None,
    )

    with pytest.raises(DependenciaNoDisponibleError):
        cliente.solicitar("POST", "/capturas")
    assert cb.estado == EstadoCircuito.OPEN

    tiempo_actual["ahora"] += 15.0
    assert cb.estado == EstadoCircuito.HALF_OPEN

    with pytest.raises(DependenciaNoDisponibleError):
        cliente.solicitar("POST", "/capturas")
    assert cb.estado == EstadoCircuito.OPEN


def test_endpoint_autorizar_pasarela_caida_devuelve_503_rfc9457_sin_persistir(
    client, db_session, monkeypatch
):
    pasarela_caida = PasarelaPagoClient(
        base_url="http://pasarela.local",
        timeout_segundos=0.5,
        max_reintentos=2,
        backoff_base_segundos=0.0,
        circuit_breaker=CircuitBreaker(nombre="pasarela", umbral_fallos=3, tiempo_reset_segundos=20.0),
        transport=httpx.MockTransport(lambda _: httpx.Response(503)),
        esperar=lambda _: None,
    )
    monkeypatch.setattr(pagos_service, "pasarela_client", pasarela_caida)

    viaje_id = f"viaje-503-{uuid.uuid4()}"
    res = client.post(
        "/pagos/autorizar",
        json={
            "viaje_id": viaje_id,
            "cliente_id": str(uuid.uuid4()),
            "tipo_vehiculo": "auto",
            "monto_estimado": 2500.0,
            "idempotency_key": f"auth-503-{uuid.uuid4()}",
        },
    )

    assert res.status_code == 503
    assert res.headers["content-type"].startswith("application/problem+json")
    assert int(res.headers["Retry-After"]) >= 1
    assert "X-Request-Id" in res.headers

    cuerpo = res.json()
    assert cuerpo["type"] == "/errores/pasarela-no-disponible"
    assert cuerpo["status"] == 503
    assert cuerpo["instance"] == "/pagos/autorizar"

    # Garantizar que no se guardó ningún pago parcial en la base
    assert db_session.scalar(select(Pago).where(Pago.viaje_id == viaje_id)) is None


def test_endpoints_capturar_y_reintegrar_ante_pasarela_caida_preservan_estado(
    client, monkeypatch
):
    # 1. Autorizar en modo simulado local
    viaje_id = f"viaje-res-{uuid.uuid4()}"
    r_auth = client.post(
        "/pagos/autorizar",
        json={
            "viaje_id": viaje_id,
            "cliente_id": str(uuid.uuid4()),
            "tipo_vehiculo": "auto",
            "monto_estimado": 1800.0,
            "idempotency_key": f"auth-{uuid.uuid4()}",
        },
    )
    assert r_auth.status_code == 200
    pago_id = r_auth.json()["pago"]["id"]

    # 2. Captura falla porque la pasarela no responde -> 503 y el pago sigue 'autorizado'
    def fallo_conexion(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("sin conexion", request=request)

    pasarela_caida = PasarelaPagoClient(
        base_url="http://pasarela.local",
        max_reintentos=2,
        backoff_base_segundos=0.0,
        circuit_breaker=CircuitBreaker(nombre="pasarela", umbral_fallos=5),
        transport=httpx.MockTransport(fallo_conexion),
        esperar=lambda _: None,
    )
    monkeypatch.setattr(pagos_service, "pasarela_client", pasarela_caida)

    r_cap_503 = client.post(
        "/pagos/capturar",
        json={
            "pago_id": pago_id,
            "monto_final": 1800.0,
            "idempotency_key": f"cap-503-{uuid.uuid4()}",
        },
    )
    assert r_cap_503.status_code == 503
    assert r_cap_503.headers["content-type"].startswith("application/problem+json")
    assert client.get(f"/pagos/{viaje_id}").json()["estado"] == "autorizado"

    # 3. Se recupera la pasarela -> captura OK
    pasarela_ok = PasarelaPagoClient(
        base_url="http://pasarela.local",
        max_reintentos=2,
        backoff_base_segundos=0.0,
        circuit_breaker=CircuitBreaker(nombre="pasarela", umbral_fallos=5),
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"estado": "ok"})),
        esperar=lambda _: None,
    )
    monkeypatch.setattr(pagos_service, "pasarela_client", pasarela_ok)
    assert (
        client.post(
            "/pagos/capturar",
            json={
                "pago_id": pago_id,
                "monto_final": 1800.0,
                "idempotency_key": f"cap-ok-{uuid.uuid4()}",
            },
        ).status_code
        == 200
    )

    # 4. Reintegro con pasarela caída -> 503 y el pago sigue 'capturado'
    monkeypatch.setattr(pagos_service, "pasarela_client", pasarela_caida)
    r_reint_503 = client.post(
        "/pagos/reintegrar",
        json={
            "pago_id": pago_id,
            "monto": 500.0,
            "idempotency_key": f"reint-503-{uuid.uuid4()}",
        },
    )
    assert r_reint_503.status_code == 503
    assert client.get(f"/pagos/{viaje_id}").json()["estado"] == "capturado"


def test_pasarela_rechazo_negocio_400_devuelve_422_sin_reintentar(client, monkeypatch):
    intentos = {"count": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        intentos["count"] += 1
        return httpx.Response(400, json={"motivo": "fondos insuficientes"})

    cb = CircuitBreaker(nombre="pasarela", umbral_fallos=2)
    pasarela_rechazo = PasarelaPagoClient(
        base_url="http://pasarela.local",
        max_reintentos=3,
        backoff_base_segundos=0.0,
        circuit_breaker=cb,
        transport=httpx.MockTransport(handler),
        esperar=lambda _: None,
    )
    monkeypatch.setattr(pagos_service, "pasarela_client", pasarela_rechazo)

    res = client.post(
        "/pagos/autorizar",
        json={
            "viaje_id": f"viaje-rech-{uuid.uuid4()}",
            "cliente_id": str(uuid.uuid4()),
            "tipo_vehiculo": "auto",
            "monto_estimado": 1500.0,
            "idempotency_key": f"auth-rech-{uuid.uuid4()}",
        },
    )

    assert res.status_code == 422
    assert res.json()["detail"] == "M7_PASARELA_RECHAZO_OPERACION"
    assert intentos["count"] == 1
    assert cb.estado == EstadoCircuito.CLOSED
