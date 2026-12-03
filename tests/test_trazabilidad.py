"""Tests de trazabilidad, logs estructurados JSON y correlación OpenTelemetry (RNF-14)."""
import io
import json
import logging
import uuid

import httpx
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.core.resiliencia import CircuitBreaker, ClienteHttpResiliente
from app.core.trazabilidad import (
    FiltroCorrelacion,
    JsonLogFormatter,
    establecer_contexto_correlacion,
    limpiar_contexto_correlacion,
    obtener_contexto_correlacion,
    registrar_entidades_correlacion,
)
from app.main import app


def test_json_formatter_emite_json_valido_con_correlacion_y_sanitizacion():
    buffer = io.StringIO()
    handler = logging.StreamHandler(buffer)
    handler.setFormatter(JsonLogFormatter(service_name="m7-test"))
    handler.addFilter(FiltroCorrelacion())

    test_logger = logging.getLogger("m7.test.json")
    test_logger.setLevel(logging.INFO)
    test_logger.propagate = False
    test_logger.addHandler(handler)

    tokens = establecer_contexto_correlacion(
        correlation_id="corr-json-01",
        request_id="req-json-01",
        viaje_id="viaje-json-01",
        reserva_id="reserva-json-01",
    )
    try:
        test_logger.info(
            "Operación procesada",
            extra={
                "http_method": "POST",
                "http_path": "/pagos/autorizar",
                "password": "super-secret-password",
                "token": "eyJhbGciOiJIUzI1NiJ9.payload.sig",
            },
        )
    finally:
        limpiar_contexto_correlacion(tokens)
        test_logger.removeHandler(handler)

    linea = buffer.getvalue().strip()
    evento = json.loads(linea)

    assert evento["level"] == "INFO"
    assert evento["service"] == "m7-test"
    assert evento["message"] == "Operación procesada"
    assert evento["correlation_id"] == "corr-json-01"
    assert evento["request_id"] == "req-json-01"
    assert evento["viaje_id"] == "viaje-json-01"
    assert evento["reserva_id"] == "reserva-json-01"
    assert evento["http_method"] == "POST"
    assert evento["http_path"] == "/pagos/autorizar"
    # Datos sensibles sanitizados (RNF-19)
    assert evento["password"] == "***"
    assert evento["token"] == "***"
    assert "timestamp" in evento


def test_correlacion_propagada_en_respuestas_exitosas_y_errores_rfc9457(client):
    # 1. Respuesta exitosa conserva X-Correlation-ID y X-Request-Id
    r_ok = client.get(
        "/health",
        headers={
            "X-Correlation-ID": "corr-ok-123",
            "X-Request-Id": "req-ok-123",
        },
    )
    assert r_ok.status_code == 200
    assert r_ok.headers["X-Correlation-ID"] == "corr-ok-123"
    assert r_ok.headers["X-Request-Id"] == "req-ok-123"

    # 2. Respuesta de error RFC 9457 también propaga X-Correlation-ID
    r_err = client.get(
        "/pagos/viaje-no-existe",
        headers={"X-Correlation-ID": "corr-err-404"},
    )
    assert r_err.status_code == 404
    assert r_err.headers["content-type"].startswith("application/problem+json")
    assert r_err.headers["X-Correlation-ID"] == "corr-err-404"

    # 3. Si falta X-Correlation-ID hereda X-Request-Id
    r_fallback = client.get("/health", headers={"X-Request-Id": "req-heredado-9"})
    assert r_fallback.status_code == 200
    assert r_fallback.headers["X-Correlation-ID"] == "req-heredado-9"

    # 4. Si X-Correlation-ID es inválido se reemplaza sin devolver 400
    r_inv = client.get("/health", headers={"X-Correlation-ID": "invalido con espacios!!!"})
    assert r_inv.status_code == 200
    assert r_inv.headers["X-Correlation-ID"] != "invalido con espacios!!!"


def test_cors_expone_x_correlation_id_al_cliente_web(client):
    response = client.get("/health", headers={"Origin": "http://localhost:3000"})

    assert response.status_code == 200
    expuestos = response.headers["access-control-expose-headers"].lower()
    assert "x-request-id" in expuestos
    assert "x-correlation-id" in expuestos


def test_middleware_emite_log_json_estructurado_con_viaje_y_reserva(client):
    buffer = io.StringIO()
    handler = logging.StreamHandler(buffer)
    handler.setFormatter(JsonLogFormatter(service_name="m7-pagos"))
    handler.addFilter(FiltroCorrelacion())

    m7_logger = logging.getLogger("m7")
    m7_logger.addHandler(handler)
    viaje_id = f"viaje-traza-{uuid.uuid4()}"

    try:
        res = client.post(
            "/pagos/autorizar",
            headers={
                "X-Correlation-ID": "corr-pago-99",
                "X-Reserva-Id": "res-777",
            },
            json={
                "viaje_id": viaje_id,
                "cliente_id": str(uuid.uuid4()),
                "tipo_vehiculo": "auto",
                "monto_estimado": 2100.0,
                "idempotency_key": f"auth-traza-{uuid.uuid4()}",
            },
        )
        assert res.status_code == 200
        assert res.headers["X-Correlation-ID"] == "corr-pago-99"
    finally:
        m7_logger.removeHandler(handler)

    lineas = [ln for ln in buffer.getvalue().splitlines() if ln.strip()]
    assert len(lineas) >= 1
    evento = json.loads(lineas[-1])

    assert evento["correlation_id"] == "corr-pago-99"
    assert evento["viaje_id"] == viaje_id
    assert evento["reserva_id"] == "res-777"
    assert evento["http_method"] == "POST"
    assert evento["http_path"] == "/pagos/autorizar"
    assert evento["status_code"] == 200
    assert evento["duration_ms"] >= 0


def test_correlacion_se_inyecta_en_span_opentelemetry_y_logs_json():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("m7.test.otel")

    buffer = io.StringIO()
    handler = logging.StreamHandler(buffer)
    handler.setFormatter(JsonLogFormatter(service_name="m7-pagos"))
    handler.addFilter(FiltroCorrelacion())
    otel_logger = logging.getLogger("m7.test.otel")
    otel_logger.setLevel(logging.INFO)
    otel_logger.propagate = False
    otel_logger.addHandler(handler)

    try:
        with tracer.start_as_current_span("operacion-prueba-m7"):
            tokens = establecer_contexto_correlacion(
                correlation_id="corr-otel-1",
                request_id="req-otel-1",
            )
            try:
                registrar_entidades_correlacion(
                    viaje_id="viaje-otel-1",
                    reserva_id="reserva-otel-1",
                )
                ctx = obtener_contexto_correlacion()
                otel_logger.info("Log dentro de span")
            finally:
                limpiar_contexto_correlacion(tokens)
    finally:
        otel_logger.removeHandler(handler)

    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    atributos = dict(spans[0].attributes or {})
    assert atributos["correlation.id"] == "corr-otel-1"
    assert atributos["request.id"] == "req-otel-1"
    assert atributos["viaje.id"] == "viaje-otel-1"
    assert atributos["reserva.id"] == "reserva-otel-1"

    assert ctx["trace_id"] is not None and len(ctx["trace_id"]) == 32
    assert ctx["span_id"] is not None and len(ctx["span_id"]) == 16

    evento = json.loads(buffer.getvalue().strip())
    assert evento["trace_id"] == ctx["trace_id"]
    assert evento["span_id"] == ctx["span_id"]
    assert evento["correlation_id"] == "corr-otel-1"
    assert evento["viaje_id"] == "viaje-otel-1"
    assert evento["reserva_id"] == "reserva-otel-1"


def test_cliente_resiliente_propaga_headers_de_correlacion():
    headers_recibidos = {}

    def handler(request: httpx.Request) -> httpx.Response:
        headers_recibidos.update(dict(request.headers))
        return httpx.Response(200, json={"estado": "ok"})

    cliente = ClienteHttpResiliente(
        nombre="pasarela",
        base_url="http://pasarela.local",
        max_reintentos=1,
        backoff_base_segundos=0.0,
        circuit_breaker=CircuitBreaker(nombre="pasarela", umbral_fallos=3),
        transport=httpx.MockTransport(handler),
        esperar=lambda _: None,
    )

    tokens = establecer_contexto_correlacion(
        correlation_id="corr-saliente-55",
        request_id="req-saliente-55",
        viaje_id="viaje-saliente-55",
        reserva_id="reserva-saliente-55",
    )
    try:
        resp = cliente.solicitar("POST", "/autorizaciones", json_body={"monto": 1000})
    finally:
        limpiar_contexto_correlacion(tokens)

    assert resp.status_code == 200
    assert headers_recibidos.get("x-correlation-id") == "corr-saliente-55"
    assert headers_recibidos.get("x-request-id") == "req-saliente-55"
    assert headers_recibidos.get("x-viaje-id") == "viaje-saliente-55"
    assert headers_recibidos.get("x-reserva-id") == "reserva-saliente-55"


def test_openapi_documenta_x_correlation_id():
    spec = app.openapi()
    assert "XCorrelationId" in spec["components"]["parameters"]
    assert "XCorrelationId" in spec["components"]["headers"]
