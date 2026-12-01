"""
Tests de privacidad, sanitización y auditoría (RNF-19).

Valida que nunca se filtren datos sensibles (token_pasarela, x-webhook-secret,
CBU, CVU, DNI, números de tarjeta/PAN de 13-19 dígitos, JWT `eyJ...`, contraseñas)
en:
1. Logs estructurados en JSON (campos `extra`, mensajes de texto libre y excepciones).
2. Respuestas de error estándar RFC 9457 (`application/problem+json`, 401/422/500).
3. Respuestas del contrato oficial `/api/v1/medios-pago` (POST, GET, PATCH, DELETE).
4. Métricas exportadas vía OpenTelemetry hacia Prometheus (nombres y etiquetas).
"""
import io
import json
import logging
import uuid

from opentelemetry import metrics
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from app.core.config import settings
from app.core.trazabilidad import (
    CLAVES_SENSIBLES,
    FiltroCorrelacion,
    JsonLogFormatter,
    MARCADOR_REDACCION,
    establecer_contexto_correlacion,
    limpiar_contexto_correlacion,
    redactar_texto_sensible,
    sanitizar_datos,
)

JWT_PRUEBA = (
    "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9"
    ".eyJzdWIiOiJjbGllbnRlLTk5OSIsInNjb3BlIjoicGFnb3M6d3JpdGUifQ"
    ".firma_super_secreta_123456"
)
PAN_16 = "4532123456789012"
PAN_16_ESPACIOS = "4532 1234 5678 9012"
PAN_16_GUIONES = "4532-1234-5678-9012"
PAN_13 = "4532123456789"
PAN_15_AMEX = "3782 822463 10005"
PAN_19 = "4532123456789012345"
TOKEN_PASARELA_PRUEBA = "tok_pasarela_privado_987654"
WEBHOOK_SECRET_PRUEBA = "whsec_ultrasecreto_2026"
CBU_PRUEBA = "2850590940090418135201"
CVU_PRUEBA = "0000003100012345678901"
DNI_PRUEBA = "38456789"


def _crear_logger_captura(nombre: str):
    """Crea un logger aislado con JsonLogFormatter y FiltroCorrelacion sobre un StringIO."""
    buffer = io.StringIO()
    handler = logging.StreamHandler(buffer)
    handler.setFormatter(JsonLogFormatter(service_name="m7-auditoria"))
    handler.addFilter(FiltroCorrelacion())

    test_logger = logging.getLogger(nombre)
    test_logger.setLevel(logging.INFO)
    test_logger.propagate = False
    test_logger.addHandler(handler)
    return test_logger, handler, buffer


def _obtener_lector_metricas() -> InMemoryMetricReader:
    """Reutiliza el InMemoryMetricReader global si ya existe o registra uno nuevo."""
    provider = metrics.get_meter_provider()
    if isinstance(provider, MeterProvider):
        for attr in ("_all_metric_readers", "_metric_readers"):
            readers = getattr(provider, attr, None)
            if readers:
                for reader in readers:
                    if isinstance(reader, InMemoryMetricReader):
                        return reader
    lector = InMemoryMetricReader()
    metrics.set_meter_provider(MeterProvider(metric_readers=[lector]))
    return lector


def test_claves_sensibles_ampliadas_redactadas_en_logs_json():
    """CLAVES_SENSIBLES cubre token_pasarela, x-webhook-secret, cbu, cvu y dni en logs JSON."""
    claves_requeridas = {
        "token_pasarela",
        "x-webhook-secret",
        "cbu",
        "cvu",
        "dni",
    }
    assert claves_requeridas.issubset(CLAVES_SENSIBLES)

    test_logger, handler, buffer = _crear_logger_captura("m7.test.privacidad.claves")
    tokens = establecer_contexto_correlacion(
        correlation_id="corr-priv-01",
        request_id="req-priv-01",
    )
    try:
        test_logger.info(
            "Intento de registro de datos de pago",
            extra={
                "token_pasarela": TOKEN_PASARELA_PRUEBA,
                "x-webhook-secret": WEBHOOK_SECRET_PRUEBA,
                "cbu": CBU_PRUEBA,
                "cvu": CVU_PRUEBA,
                "dni": DNI_PRUEBA,
                "payload_anidado": {
                    "X-Webhook-Secret": WEBHOOK_SECRET_PRUEBA,
                    "CBU": CBU_PRUEBA,
                    "CVU": CVU_PRUEBA,
                    "DNI": DNI_PRUEBA,
                    "token_pasarela": TOKEN_PASARELA_PRUEBA,
                    "alias": "Visa personal",
                },
                "lista_objetos": [
                    {"dni": DNI_PRUEBA, "ultimos_4": "4242"},
                ],
            },
        )
    finally:
        limpiar_contexto_correlacion(tokens)
        test_logger.removeHandler(handler)

    linea = buffer.getvalue().strip()
    evento = json.loads(linea)

    for clave in ("token_pasarela", "x-webhook-secret", "cbu", "cvu", "dni"):
        assert evento[clave] == MARCADOR_REDACCION

    anidado = evento["payload_anidado"]
    assert anidado["X-Webhook-Secret"] == MARCADOR_REDACCION
    assert anidado["CBU"] == MARCADOR_REDACCION
    assert anidado["CVU"] == MARCADOR_REDACCION
    assert anidado["DNI"] == MARCADOR_REDACCION
    assert anidado["token_pasarela"] == MARCADOR_REDACCION
    assert anidado["alias"] == "Visa personal"
    assert evento["lista_objetos"][0]["dni"] == MARCADOR_REDACCION
    assert evento["lista_objetos"][0]["ultimos_4"] == "4242"

    for secreto in (
        TOKEN_PASARELA_PRUEBA,
        WEBHOOK_SECRET_PRUEBA,
        CBU_PRUEBA,
        CVU_PRUEBA,
        DNI_PRUEBA,
    ):
        assert secreto not in linea


def test_redaccion_regex_tarjetas_y_jwt_en_texto_libre_y_excepciones():
    """Los números de tarjeta (13-19 dígitos) y JWT (eyJ...) se redactan en texto libre y tracebacks."""
    # Redacción directa de variantes de tarjeta y JWT
    for candidato in (
        PAN_13,
        PAN_15_AMEX,
        PAN_16,
        PAN_16_ESPACIOS,
        PAN_16_GUIONES,
        PAN_19,
        JWT_PRUEBA,
    ):
        texto = f"Error al procesar credencial {candidato} en solicitud"
        redactado = redactar_texto_sensible(texto)
        assert candidato not in redactado
        assert MARCADOR_REDACCION in redactado

    # Sin falsos positivos en UUIDs, importes, timestamps ni últimos 4 dígitos
    uuid_normal = "550e8400-e29b-41d4-a716-446655440000"
    uuid_numerico = "12345678-1234-4123-8123-123456789012"
    texto_seguro = (
        f"Viaje {uuid_normal} cliente {uuid_numerico} monto=1500.50 "
        "ultimos_4=4242 fecha=2026-12-01T12:49:35+00:00"
    )
    assert redactar_texto_sensible(texto_seguro) == texto_seguro

    # Redacción en JsonLogFormatter (message, extra de texto libre y exception)
    test_logger, handler, buffer = _crear_logger_captura("m7.test.privacidad.regex")
    try:
        test_logger.warning(
            "Rechazo pasarela tarjeta %s con header Bearer %s",
            PAN_16_ESPACIOS,
            JWT_PRUEBA,
            extra={
                "detalle_texto": f"PAN={PAN_16_GUIONES} token={JWT_PRUEBA}",
            },
        )
        try:
            raise RuntimeError(
                f"Fallo enviando PAN {PAN_16} con JWT {JWT_PRUEBA}"
            )
        except RuntimeError:
            test_logger.exception("Excepción procesando cobro %s", PAN_19)
    finally:
        test_logger.removeHandler(handler)

    lineas = [ln for ln in buffer.getvalue().splitlines() if ln.strip()]
    assert len(lineas) == 2

    salida_completa = "\n".join(lineas)
    for sensible in (PAN_16, PAN_16_ESPACIOS, PAN_16_GUIONES, PAN_19, JWT_PRUEBA):
        assert sensible not in salida_completa

    ev_warn = json.loads(lineas[0])
    assert MARCADOR_REDACCION in ev_warn["message"]
    assert MARCADOR_REDACCION in ev_warn["detalle_texto"]

    ev_err = json.loads(lineas[1])
    assert MARCADOR_REDACCION in ev_err["message"]
    assert "exception" in ev_err
    assert MARCADOR_REDACCION in ev_err["exception"]


def test_sanitizar_datos_maneja_tuplas_y_cadenas():
    """sanitizar_datos sanitiza cadenas sueltas, tuplas y estructuras mixtas."""
    estructura = {
        "mensajes": (f"Bearer {JWT_PRUEBA}", f"Card {PAN_16}"),
        "nota": f"Token: {JWT_PRUEBA}",
        "cbu": CBU_PRUEBA,
    }
    limpio = sanitizar_datos(estructura)
    assert limpio["cbu"] == MARCADOR_REDACCION
    assert JWT_PRUEBA not in limpio["nota"]
    assert isinstance(limpio["mensajes"], tuple)
    assert JWT_PRUEBA not in limpio["mensajes"][0]
    assert PAN_16 not in limpio["mensajes"][1]


def test_errores_rfc9457_nunca_filtran_datos_sensibles(client):
    """Errores RFC 9457 (422 y 401) jamás reflejan token_pasarela, PAN, CBU/CVU/DNI, webhook secret ni JWT."""
    cliente_id = str(uuid.uuid4())

    # 1. Error 422 por enviar token_pasarela en efectivo
    r_ef = client.post(
        "/api/v1/medios-pago",
        json={
            "cliente_id": cliente_id,
            "tipo": "efectivo",
            "token_pasarela": TOKEN_PASARELA_PRUEBA,
        },
    )
    assert r_ef.status_code == 422
    assert r_ef.headers["content-type"].startswith("application/problem+json")
    assert TOKEN_PASARELA_PRUEBA not in r_ef.text

    # 2. Error 422 por enviar PAN completo en ultimos_4 y campos prohibidos cbu/cvu/dni
    r_pan = client.post(
        "/api/v1/medios-pago",
        json={
            "cliente_id": cliente_id,
            "tipo": "tarjeta",
            "token_pasarela": TOKEN_PASARELA_PRUEBA,
            "ultimos_4": PAN_16,
            "cbu": CBU_PRUEBA,
            "cvu": CVU_PRUEBA,
            "dni": DNI_PRUEBA,
        },
    )
    assert r_pan.status_code == 422
    assert r_pan.headers["content-type"].startswith("application/problem+json")
    for secreto in (TOKEN_PASARELA_PRUEBA, PAN_16, CBU_PRUEBA, CVU_PRUEBA, DNI_PRUEBA):
        assert secreto not in r_pan.text

    # 3. Error 401 por X-Webhook-Secret inválido
    prev_secret = settings.WEBHOOK_PASARELA_SECRET
    try:
        settings.WEBHOOK_PASARELA_SECRET = WEBHOOK_SECRET_PRUEBA
        secreto_enviado = "whsec_enviado_incorrecto_999"
        r_wh = client.post(
            "/api/v1/pagos/webhooks/pasarela",
            headers={"X-Webhook-Secret": secreto_enviado},
            json={
                "pago_id": str(uuid.uuid4()),
                "estado": "aprobado",
                "referencia_pasarela": "ref-1",
            },
        )
        assert r_wh.status_code == 401
        assert r_wh.headers["content-type"].startswith("application/problem+json")
        assert WEBHOOK_SECRET_PRUEBA not in r_wh.text
        assert secreto_enviado not in r_wh.text
    finally:
        settings.WEBHOOK_PASARELA_SECRET = prev_secret

    # 4. Error 401 por JWT inválido con AUTH_DISABLED=False
    prev_auth = settings.AUTH_DISABLED
    try:
        settings.AUTH_DISABLED = False
        r_auth = client.get(
            "/api/v1/medios-pago",
            headers={"Authorization": f"Bearer {JWT_PRUEBA}"},
        )
        assert r_auth.status_code == 401
        assert r_auth.headers["content-type"].startswith("application/problem+json")
        assert JWT_PRUEBA not in r_auth.text
    finally:
        settings.AUTH_DISABLED = prev_auth


def test_medios_pago_v1_nunca_expone_token_pasarela_en_respuestas_ni_logs(client):
    """POST, GET, PATCH y DELETE /api/v1/medios-pago nunca exponen token_pasarela ni en JSON ni en logs."""
    cliente_id = str(uuid.uuid4())
    token_tarjeta = "tok_visa_secreto_auditoria_001"
    token_billetera = "tok_mp_secreto_auditoria_002"

    buffer = io.StringIO()
    handler = logging.StreamHandler(buffer)
    handler.setFormatter(JsonLogFormatter(service_name="m7-pagos"))
    handler.addFilter(FiltroCorrelacion())
    m7_logger = logging.getLogger("m7")
    m7_logger.addHandler(handler)

    try:
        r_post_tar = client.post(
            "/api/v1/medios-pago",
            json={
                "cliente_id": cliente_id,
                "tipo": "tarjeta",
                "token_pasarela": token_tarjeta,
                "ultimos_4": "4242",
                "alias": "Visa Auditoría",
            },
        )
        assert r_post_tar.status_code == 201
        medio_tar = r_post_tar.json()
        assert "token_pasarela" not in medio_tar
        assert token_tarjeta not in r_post_tar.text

        r_post_bill = client.post(
            "/api/v1/medios-pago",
            json={
                "cliente_id": cliente_id,
                "tipo": "billetera_virtual",
                "token_pasarela": token_billetera,
                "alias": "Billetera Auditoría",
            },
        )
        assert r_post_bill.status_code == 201
        medio_bill = r_post_bill.json()
        assert "token_pasarela" not in medio_bill
        assert token_billetera not in r_post_bill.text

        r_get = client.get(f"/api/v1/medios-pago?cliente_id={cliente_id}")
        assert r_get.status_code == 200
        items = r_get.json()["items"]
        assert len(items) == 2
        assert all("token_pasarela" not in item for item in items)
        assert token_tarjeta not in r_get.text
        assert token_billetera not in r_get.text

        r_patch = client.patch(
            f"/api/v1/medios-pago/{medio_bill['id']}",
            json={"alias": "Billetera Renombrada", "predeterminado": True},
        )
        assert r_patch.status_code == 200
        assert "token_pasarela" not in r_patch.json()
        assert token_billetera not in r_patch.text

        r_del = client.delete(f"/api/v1/medios-pago/{medio_tar['id']}")
        assert r_del.status_code == 204
    finally:
        m7_logger.removeHandler(handler)

    logs_emitidos = buffer.getvalue()
    assert token_tarjeta not in logs_emitidos
    assert token_billetera not in logs_emitidos


def test_metricas_prometheus_nunca_filtran_datos_sensibles(client):
    """Las métricas OpenTelemetry/Prometheus jamás exponen PAN, JWT, secretos ni PII en sus etiquetas."""
    lector = _obtener_lector_metricas()
    cliente_id = str(uuid.uuid4())

    # 1. Tráfico normal y malicioso con PAN / JWT en campos que alimentan etiquetas de métricas
    r_ok = client.post(
        "/tarifas/estimar",
        json={"tipo_vehiculo": "auto", "distancia_km": 4, "tiempo_min": 8},
    )
    assert r_ok.status_code == 200

    r_pan = client.post(
        "/tarifas/estimar",
        json={"tipo_vehiculo": PAN_16, "distancia_km": 4, "tiempo_min": 8},
    )
    assert r_pan.status_code == 400

    r_jwt = client.post(
        "/tarifas/estimar",
        json={"tipo_vehiculo": JWT_PRUEBA, "distancia_km": 4, "tiempo_min": 8},
    )
    assert r_jwt.status_code == 400

    r_pago = client.post(
        "/pagos/autorizar",
        json={
            "viaje_id": f"viaje-aud-{uuid.uuid4()}",
            "cliente_id": cliente_id,
            "tipo_vehiculo": "auto",
            "monto_estimado": 1200.0,
            "idempotency_key": f"idem-aud-{uuid.uuid4()}",
        },
    )
    assert r_pago.status_code == 200

    r_cap_404 = client.post(
        "/pagos/capturar",
        json={"pago_id": "no-existe", "idempotency_key": f"cap-aud-{uuid.uuid4()}"},
    )
    assert r_cap_404.status_code == 404

    datos = lector.get_metrics_data()
    assert datos is not None

    claves_prohibidas = set(CLAVES_SENSIBLES) | {
        "cliente_id",
        "conductor_id",
        "beneficiario_id",
        "email",
        "sub",
    }
    valores_prohibidos = (
        PAN_16,
        JWT_PRUEBA,
        JWT_PRUEBA.lower(),
        TOKEN_PASARELA_PRUEBA,
        WEBHOOK_SECRET_PRUEBA,
        CBU_PRUEBA,
        CVU_PRUEBA,
        DNI_PRUEBA,
        cliente_id,
    )

    metricas_inspeccionadas = 0
    for recurso in datos.resource_metrics:
        for alcance in recurso.scope_metrics:
            for metrica in alcance.metrics:
                metricas_inspeccionadas += 1
                for punto in metrica.data.data_points:
                    atributos = punto.attributes or {}
                    for k, v in atributos.items():
                        assert str(k).strip().lower() not in claves_prohibidas
                        valor_str = str(v)
                        for prohibido in valores_prohibidos:
                            assert prohibido not in valor_str

    assert metricas_inspeccionadas >= 2
