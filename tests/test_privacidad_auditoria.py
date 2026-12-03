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
import sys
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

MUESTRA_JWT = (
    "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9"
    ".eyJzdWIiOiJjbGllbnRlLTk5OSIsInNjb3BlIjoicGFnb3M6d3JpdGUifQ"
    ".firma_ficticia_test_123456"
)
MUESTRA_PAN_16 = "4532123456789012"
MUESTRA_PAN_16_ESPACIOS = "4532 1234 5678 9012"
MUESTRA_PAN_16_GUIONES = "4532-1234-5678-9012"
MUESTRA_PAN_13 = "4532123456789"
MUESTRA_PAN_15_AMEX = "3782 822463 10005"
MUESTRA_PAN_19 = "4532123456789012345"
MUESTRA_PASARELA = "tok_pasarela_ficticio_987654"
MUESTRA_WEBHOOK = "whsec_ficticio_test_2026"
MUESTRA_CBU = "2850590940090418135201"
MUESTRA_CVU = "0000003100012345678901"
MUESTRA_DNI = "38456789"


def _formatear_registro_json(
    mensaje: str,
    *args,
    nivel: int = logging.INFO,
    extra: dict | None = None,
    exc_info=None,
) -> str:
    """Ejecuta FiltroCorrelacion + JsonLogFormatter directamente sobre un LogRecord."""
    record = logging.LogRecord(
        name="m7.test.privacidad",
        level=nivel,
        pathname=__file__,
        lineno=1,
        msg=mensaje,
        args=args,
        exc_info=exc_info,
    )
    if extra:
        for clave, valor in extra.items():
            setattr(record, clave, valor)
    FiltroCorrelacion().filter(record)
    return JsonLogFormatter(service_name="m7-auditoria").format(record)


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

    tokens = establecer_contexto_correlacion(
        correlation_id="corr-priv-01",
        request_id="req-priv-01",
    )
    try:
        linea = _formatear_registro_json(
            "Intento de registro de datos de pago",
            extra={
                "token_pasarela": MUESTRA_PASARELA,
                "x-webhook-secret": MUESTRA_WEBHOOK,
                "cbu": MUESTRA_CBU,
                "cvu": MUESTRA_CVU,
                "dni": MUESTRA_DNI,
                "payload_anidado": {
                    "X-Webhook-Secret": MUESTRA_WEBHOOK,
                    "CBU": MUESTRA_CBU,
                    "CVU": MUESTRA_CVU,
                    "DNI": MUESTRA_DNI,
                    "token_pasarela": MUESTRA_PASARELA,
                    "alias": "Visa personal",
                },
                "lista_objetos": [
                    {"dni": MUESTRA_DNI, "ultimos_4": "4242"},
                ],
            },
        )
    finally:
        limpiar_contexto_correlacion(tokens)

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

    for muestra in (
        MUESTRA_PASARELA,
        MUESTRA_WEBHOOK,
        MUESTRA_CBU,
        MUESTRA_CVU,
        MUESTRA_DNI,
    ):
        assert muestra not in linea


def test_redaccion_regex_tarjetas_y_jwt_en_texto_libre_y_excepciones():
    """Los números de tarjeta (13-19 dígitos) y JWT (eyJ...) se redactan en texto libre y tracebacks."""
    # Redacción directa de variantes de tarjeta y JWT
    for candidato in (
        MUESTRA_PAN_13,
        MUESTRA_PAN_15_AMEX,
        MUESTRA_PAN_16,
        MUESTRA_PAN_16_ESPACIOS,
        MUESTRA_PAN_16_GUIONES,
        MUESTRA_PAN_19,
        MUESTRA_JWT,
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
    linea_warn = _formatear_registro_json(
        "Rechazo pasarela tarjeta %s con header Bearer %s",
        MUESTRA_PAN_16_ESPACIOS,
        MUESTRA_JWT,
        nivel=logging.WARNING,
        extra={
            "detalle_texto": f"PAN={MUESTRA_PAN_16_GUIONES} token={MUESTRA_JWT}",
        },
    )

    try:
        raise RuntimeError(
            f"Fallo enviando PAN {MUESTRA_PAN_16} con JWT {MUESTRA_JWT}"
        )
    except RuntimeError:
        linea_err = _formatear_registro_json(
            "Excepción procesando cobro %s",
            MUESTRA_PAN_19,
            nivel=logging.ERROR,
            exc_info=sys.exc_info(),
        )

    salida_completa = f"{linea_warn}\n{linea_err}"
    for sensible in (
        MUESTRA_PAN_16,
        MUESTRA_PAN_16_ESPACIOS,
        MUESTRA_PAN_16_GUIONES,
        MUESTRA_PAN_19,
        MUESTRA_JWT,
    ):
        assert sensible not in salida_completa

    ev_warn = json.loads(linea_warn)
    assert MARCADOR_REDACCION in ev_warn["message"]
    assert MARCADOR_REDACCION in ev_warn["detalle_texto"]

    ev_err = json.loads(linea_err)
    assert MARCADOR_REDACCION in ev_err["message"]
    assert "exception" in ev_err
    assert MARCADOR_REDACCION in ev_err["exception"]


def test_sanitizar_datos_maneja_tuplas_y_cadenas():
    """sanitizar_datos sanitiza cadenas sueltas, tuplas y estructuras mixtas."""
    estructura = {
        "mensajes": (f"Bearer {MUESTRA_JWT}", f"Card {MUESTRA_PAN_16}"),
        "nota": f"Token: {MUESTRA_JWT}",
        "cbu": MUESTRA_CBU,
    }
    limpio = sanitizar_datos(estructura)
    assert limpio["cbu"] == MARCADOR_REDACCION
    assert MUESTRA_JWT not in limpio["nota"]
    assert isinstance(limpio["mensajes"], tuple)
    assert MUESTRA_JWT not in limpio["mensajes"][0]
    assert MUESTRA_PAN_16 not in limpio["mensajes"][1]


def test_errores_rfc9457_nunca_filtran_datos_sensibles(client):
    """Errores RFC 9457 (422 y 401) jamás reflejan token_pasarela, PAN, CBU/CVU/DNI, webhook secret ni JWT."""
    cliente_id = str(uuid.uuid4())

    # 1. Error 422 por enviar token_pasarela en efectivo
    r_ef = client.post(
        "/api/v1/medios-pago",
        json={
            "cliente_id": cliente_id,
            "tipo": "efectivo",
            "token_pasarela": MUESTRA_PASARELA,
        },
    )
    assert r_ef.status_code == 422
    assert r_ef.headers["content-type"].startswith("application/problem+json")
    assert MUESTRA_PASARELA not in r_ef.text

    # 2. Error 422 por enviar PAN completo en ultimos_4 y campos prohibidos cbu/cvu/dni
    r_pan = client.post(
        "/api/v1/medios-pago",
        json={
            "cliente_id": cliente_id,
            "tipo": "tarjeta",
            "token_pasarela": MUESTRA_PASARELA,
            "ultimos_4": MUESTRA_PAN_16,
            "cbu": MUESTRA_CBU,
            "cvu": MUESTRA_CVU,
            "dni": MUESTRA_DNI,
        },
    )
    assert r_pan.status_code == 422
    assert r_pan.headers["content-type"].startswith("application/problem+json")
    for muestra in (
        MUESTRA_PASARELA,
        MUESTRA_PAN_16,
        MUESTRA_CBU,
        MUESTRA_CVU,
        MUESTRA_DNI,
    ):
        assert muestra not in r_pan.text

    # 3. Error 401 por X-Webhook-Secret inválido
    prev_valor = settings.WEBHOOK_PASARELA_SECRET
    try:
        settings.WEBHOOK_PASARELA_SECRET = MUESTRA_WEBHOOK
        valor_enviado = "whsec_enviado_incorrecto_999"
        r_wh = client.post(
            "/api/v1/pagos/webhooks/pasarela",
            headers={"X-Webhook-Secret": valor_enviado},
            json={
                "pago_id": str(uuid.uuid4()),
                "estado": "aprobado",
                "referencia_pasarela": "ref-1",
            },
        )
        assert r_wh.status_code == 401
        assert r_wh.headers["content-type"].startswith("application/problem+json")
        assert MUESTRA_WEBHOOK not in r_wh.text
        assert valor_enviado not in r_wh.text
    finally:
        settings.WEBHOOK_PASARELA_SECRET = prev_valor

    # 4. Error 401 por JWT inválido con AUTH_DISABLED=False
    prev_auth = settings.AUTH_DISABLED
    try:
        settings.AUTH_DISABLED = False
        r_auth = client.get(
            "/api/v1/medios-pago",
            headers={"Authorization": f"Bearer {MUESTRA_JWT}"},
        )
        assert r_auth.status_code == 401
        assert r_auth.headers["content-type"].startswith("application/problem+json")
        assert MUESTRA_JWT not in r_auth.text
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
        json={"tipo_vehiculo": MUESTRA_PAN_16, "distancia_km": 4, "tiempo_min": 8},
    )
    assert r_pan.status_code == 400

    r_jwt = client.post(
        "/tarifas/estimar",
        json={"tipo_vehiculo": MUESTRA_JWT, "distancia_km": 4, "tiempo_min": 8},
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
        MUESTRA_PAN_16,
        MUESTRA_JWT,
        MUESTRA_JWT.lower(),
        MUESTRA_PASARELA,
        MUESTRA_WEBHOOK,
        MUESTRA_CBU,
        MUESTRA_CVU,
        MUESTRA_DNI,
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
