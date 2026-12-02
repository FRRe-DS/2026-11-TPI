"""Tests del adaptador de Mercado Pago (RNF-06, RNF-13, RNF-19) sin salir a internet."""
import hashlib
import hmac
import json
import logging
import uuid
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi import HTTPException
from sqlalchemy import select

from app.clients.pasarela import PasarelaPagoClient, parsear_token_pasarela
from app.core.config import settings
from app.core.resiliencia import CircuitBreaker, DependenciaNoDisponibleError
from app.core.trazabilidad import JsonLogFormatter, redactar_texto_sensible
from app.models.pagos import MovimientoPago, PagoContrato
from app.services import medios_pago_v1 as medios_service
from app.services import pagos_v1 as pagos_service

ACCESS_TOKEN = "TEST-1234567890123456-abcdef-ffffffffffffffffffffffffffffffff-123456789"
MP_URL = "https://api.mercadopago.com"
WEBHOOK_SECRET = "secreto-webhook-de-prueba"
RUTA_WEBHOOK = "/api/v1/pagos/webhooks/mercadopago"


def _cliente_mp(handler, **kwargs) -> PasarelaPagoClient:
    return PasarelaPagoClient(
        base_url=MP_URL,
        proveedor="auto",
        access_token=ACCESS_TOKEN,
        timeout_segundos=kwargs.pop("timeout_segundos", 0.5),
        max_reintentos=kwargs.pop("max_reintentos", 0),
        backoff_base_segundos=0.0,
        circuit_breaker=kwargs.pop(
            "circuit_breaker",
            CircuitBreaker(nombre="pasarela", umbral_fallos=5, tiempo_reset_segundos=30.0),
        ),
        transport=httpx.MockTransport(handler),
        esperar=lambda _: None,
    )


class _MercadoPagoFalso:
    """Servidor mínimo de /v1/payments que registra cada solicitud."""

    def __init__(self, status_autorizacion: str = "approved") -> None:
        self.status_autorizacion = status_autorizacion
        self.solicitudes: list[httpx.Request] = []
        self.pagos: dict[str, dict] = {}
        self._siguiente_id = 1000

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.solicitudes.append(request)
        ruta = request.url.path
        if request.method == "POST" and ruta == "/v1/payments":
            body = json.loads(request.content)
            self._siguiente_id += 1
            pago = {
                "id": self._siguiente_id,
                "status": self.status_autorizacion,
                "external_reference": body.get("external_reference"),
                "transaction_amount": body.get("transaction_amount"),
            }
            self.pagos[str(self._siguiente_id)] = pago
            return httpx.Response(201, json=pago)
        if request.method == "GET" and ruta.startswith("/v1/payments/"):
            pago = self.pagos.get(ruta.rsplit("/", 1)[-1])
            if pago is None:
                return httpx.Response(404, json={"message": "not found"})
            return httpx.Response(200, json=pago)
        if request.method == "POST" and ruta.endswith("/refunds"):
            return httpx.Response(201, json={"id": 77, "status": "approved"})
        return httpx.Response(200, json={"id": 1, "status": "approved"})

    def json_de(self, indice: int) -> dict:
        return json.loads(self.solicitudes[indice].content)


# ------------------------------------------------------------------- adaptador


def test_parsear_token_estructurado_y_simple():
    completo = parsear_token_pasarela("mp|card_tok_1|master|310")
    assert completo == {
        "card_token": "card_tok_1",
        "payment_method_id": "master",
        "issuer_id": "310",
    }
    simple = parsear_token_pasarela("card_tok_2")
    assert simple["card_token"] == "card_tok_2"
    assert simple["payment_method_id"] == "visa"
    assert simple["issuer_id"] is None
    with pytest.raises(ValueError):
        parsear_token_pasarela("mp||visa")


def test_modos_simulado_y_generico_conservan_comportamiento():
    simulado = PasarelaPagoClient(base_url="", access_token=ACCESS_TOKEN)
    assert simulado.es_mercadopago is False
    resultado = simulado.autorizar("v1", "c1", 100.0, "idem-1")
    assert resultado == {"modo": "simulado", "estado": "aprobado"}

    rutas: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        rutas.append(request.url.path)
        return httpx.Response(200, json={"estado": "ok"})

    generico = PasarelaPagoClient(
        base_url="http://pasarela.local",
        proveedor="auto",
        access_token=ACCESS_TOKEN,
        transport=httpx.MockTransport(handler),
        esperar=lambda _: None,
    )
    assert generico.es_mercadopago is False
    generico.autorizar("v1", "c1", 100.0, "idem-2", token_pasarela="mp|tok|visa")
    assert rutas == ["/autorizaciones"]


@pytest.mark.parametrize(
    "url, esperado",
    [
        ("https://api.mercadopago.com", True),
        ("https://API.MercadoPago.com/v1", True),
        ("https://mercadopago.com", True),
        ("https://evil.com/mercadopago.com", False),
        ("https://mercadopago.com.evil.com", False),
        ("https://notmercadopago.com", False),
        ("https://evil.com/?u=api.mercadopago.com", False),
    ],
)
def test_modo_auto_valida_el_host_y_no_una_subcadena(url, esperado):
    """CodeQL py/incomplete-url-substring-sanitization: el token no sale a otro host."""
    cliente = PasarelaPagoClient(base_url=url, proveedor="auto", access_token=ACCESS_TOKEN)
    assert cliente.es_mercadopago is esperado


def test_autorizar_envia_headers_y_body_de_mercadopago(monkeypatch):
    monkeypatch.setattr(settings, "MP_NOTIFICATION_URL", "https://m7.example/api/v1/pagos/webhooks/mercadopago")
    monkeypatch.setattr(settings, "MP_CAPTURE_INMEDIATO", True)
    mp = _MercadoPagoFalso("approved")
    cliente = _cliente_mp(mp)
    assert cliente.es_mercadopago is True

    resultado = cliente.autorizar(
        "viaje-1",
        "cliente-1",
        2500.456,
        "idem-autorizar",
        token_pasarela="mp|card_tok_abc|master|310",
        external_reference="pago-123",
    )

    assert resultado == {
        "modo": "mercadopago",
        "estado": "aprobado",
        "mp_status": "approved",
        "referencia_externa": "1001",
    }
    solicitud = mp.solicitudes[0]
    assert solicitud.method == "POST"
    assert solicitud.url.path == "/v1/payments"
    assert solicitud.headers["Authorization"] == f"Bearer {ACCESS_TOKEN}"
    assert solicitud.headers["X-Idempotency-Key"] == "idem-autorizar"
    body = mp.json_de(0)
    assert body["transaction_amount"] == 2500.46
    assert body["token"] == "card_tok_abc"
    assert body["payment_method_id"] == "master"
    assert body["issuer_id"] == "310"
    assert body["installments"] == 1
    assert body["capture"] is True
    assert body["external_reference"] == "pago-123"
    assert body["payer"] == {"email": settings.MP_DEFAULT_PAYER_EMAIL}
    assert body["notification_url"].endswith("/webhooks/mercadopago")


@pytest.mark.parametrize(
    "mp_status,estado",
    [("in_process", "pendiente"), ("authorized", "pendiente"), ("pending", "pendiente")],
)
def test_autorizar_mapea_estados_pendientes(mp_status, estado):
    cliente = _cliente_mp(_MercadoPagoFalso(mp_status))
    resultado = cliente.autorizar("v", "c", 10.0, "k", token_pasarela="tok")
    assert resultado["estado"] == estado
    assert resultado["mp_status"] == mp_status


@pytest.mark.parametrize("mp_status", ["rejected", "cancelled"])
def test_autorizar_rechazado_devuelve_422(mp_status):
    cliente = _cliente_mp(_MercadoPagoFalso(mp_status))
    with pytest.raises(HTTPException) as exc:
        cliente.autorizar("v", "c", 10.0, "k", token_pasarela="tok")
    assert exc.value.status_code == 422
    assert exc.value.detail == "M7_PASARELA_RECHAZO_OPERACION"


def test_capturar_cancelar_y_reintegrar_total_y_parcial():
    mp = _MercadoPagoFalso()
    cliente = _cliente_mp(mp)

    cliente.capturar("pago-1", 1500.0, "idem-cap", referencia_externa="555")
    cliente.cancelar_autorizacion("pago-1", "idem-can", referencia_externa="555")
    cliente.reintegrar("pago-1", 1500.0, "total", "idem-tot", referencia_externa="555", es_total=True)
    cliente.reintegrar("pago-1", 300.0, "parcial", "idem-par", referencia_externa="555")

    captura, cancelacion, total, parcial = mp.solicitudes
    assert (captura.method, captura.url.path) == ("PUT", "/v1/payments/555")
    assert mp.json_de(0) == {"capture": True, "transaction_amount": 1500.0}
    assert (cancelacion.method, cancelacion.url.path) == ("PUT", "/v1/payments/555")
    assert mp.json_de(1) == {"status": "cancelled"}
    assert (total.method, total.url.path) == ("POST", "/v1/payments/555/refunds")
    assert mp.json_de(2) == {}
    assert total.headers["X-Idempotency-Key"] == "idem-tot"
    assert (parcial.method, parcial.url.path) == ("POST", "/v1/payments/555/refunds")
    assert mp.json_de(3) == {"amount": 300.0}


def test_reintentos_y_circuit_breaker_con_mercadopago():
    intentos = {"n": 0}

    def caido(_: httpx.Request) -> httpx.Response:
        intentos["n"] += 1
        return httpx.Response(503)

    breaker = CircuitBreaker(nombre="pasarela", umbral_fallos=2, tiempo_reset_segundos=30.0)
    cliente = _cliente_mp(caido, max_reintentos=2, circuit_breaker=breaker)

    for _ in range(2):
        with pytest.raises(DependenciaNoDisponibleError):
            cliente.autorizar("v", "c", 10.0, "k", token_pasarela="tok")
    assert intentos["n"] == 4  # 2 llamadas x 2 intentos (max_reintentos = intentos totales)

    with pytest.raises(DependenciaNoDisponibleError) as exc:
        cliente.autorizar("v", "c", 10.0, "k", token_pasarela="tok")
    assert intentos["n"] == 4  # circuito abierto: no sale a la red
    assert exc.value.retry_after >= 1


def test_endpoint_pago_con_mercadopago_caido_devuelve_503_con_retry_after(client, monkeypatch):
    cliente_id, viaje_id = _registrar_tarjeta_y_tarifa(client)
    cliente = _cliente_mp(lambda _: httpx.Response(503), max_reintentos=1)
    monkeypatch.setattr(pagos_service, "pasarela_client", cliente)

    res = client.post(
        "/api/v1/pagos",
        json=_cuerpo_pago(viaje_id, cliente_id),
        headers={"Idempotency-Key": f"idem-503-{viaje_id}"},
    )
    assert res.status_code == 503
    assert res.headers["content-type"].startswith("application/problem+json")
    assert int(res.headers["Retry-After"]) >= 1


# ------------------------------------------------------------------- servicios


def _crear_tarifa_final(client, viaje_id: str) -> None:
    res = client.post(
        f"/api/v1/tarifas/viajes/{viaje_id}/tarifa-final",
        json={"tipo_vehiculo": "auto", "distancia_real_km": 10.0, "duracion_real_min": 20.0},
    )
    assert res.status_code == 201, res.text


def _registrar_tarjeta_y_tarifa(client, token: str = "mp|card_tok_xyz|visa") -> tuple[str, str]:
    cliente_id = str(uuid.uuid4())
    res = client.post(
        "/api/v1/medios-pago",
        json={
            "cliente_id": cliente_id,
            "tipo": "tarjeta",
            "token_pasarela": token,
            "ultimos_4": "4242",
        },
    )
    assert res.status_code == 201, res.text
    viaje_id = str(uuid.uuid4())
    _crear_tarifa_final(client, viaje_id)
    return cliente_id, viaje_id


def _cuerpo_pago(viaje_id: str, cliente_id: str) -> dict:
    return {
        "viaje_id": viaje_id,
        "cliente_id": cliente_id,
        "beneficiario_id": str(uuid.uuid4()),
        "monto": 3000.0,
        "metodo": "tarjeta",
    }


def test_crear_pago_aprobado_por_mercadopago(client, db_session, monkeypatch):
    cliente_id, viaje_id = _registrar_tarjeta_y_tarifa(client)
    mp = _MercadoPagoFalso("approved")
    monkeypatch.setattr(pagos_service, "pasarela_client", _cliente_mp(mp))

    res = client.post(
        "/api/v1/pagos",
        json=_cuerpo_pago(viaje_id, cliente_id),
        headers={"Idempotency-Key": f"idem-apro-{viaje_id}"},
    )
    assert res.status_code == 201, res.text
    cuerpo = res.json()
    assert cuerpo["estado"] == "aprobado"
    assert cuerpo["referencia_externa"] == "1001"
    assert mp.json_de(0)["external_reference"] == cuerpo["id"]
    assert mp.json_de(0)["token"] == "card_tok_xyz"

    movimientos = db_session.scalars(
        select(MovimientoPago).where(MovimientoPago.pago_id == cuerpo["id"])
    ).all()
    assert {m.tipo for m in movimientos} == {"registro", "aprobacion"}
    assert any(m.actor == "pasarela" for m in movimientos if m.tipo == "aprobacion")


def test_crear_pago_in_process_queda_pendiente(client, monkeypatch):
    cliente_id, viaje_id = _registrar_tarjeta_y_tarifa(client)
    monkeypatch.setattr(pagos_service, "pasarela_client", _cliente_mp(_MercadoPagoFalso("in_process")))

    res = client.post(
        "/api/v1/pagos",
        json=_cuerpo_pago(viaje_id, cliente_id),
        headers={"Idempotency-Key": f"idem-proc-{viaje_id}"},
    )
    assert res.status_code == 201, res.text
    assert res.json()["estado"] == "pendiente"
    assert res.json()["referencia_externa"] == "1001"


def test_crear_pago_sin_medio_tokenizado_devuelve_422(client, monkeypatch):
    viaje_id = str(uuid.uuid4())
    _crear_tarifa_final(client, viaje_id)
    mp = _MercadoPagoFalso()
    monkeypatch.setattr(pagos_service, "pasarela_client", _cliente_mp(mp))

    res = client.post(
        "/api/v1/pagos",
        json=_cuerpo_pago(viaje_id, str(uuid.uuid4())),
        headers={"Idempotency-Key": f"idem-sin-tok-{viaje_id}"},
    )
    assert res.status_code == 422
    assert res.json()["title"] == "Medio de pago tokenizado requerido"
    assert mp.solicitudes == []


def test_reembolso_total_con_mercadopago_usa_referencia_externa(client, monkeypatch):
    cliente_id, viaje_id = _registrar_tarjeta_y_tarifa(client)
    mp = _MercadoPagoFalso("approved")
    monkeypatch.setattr(pagos_service, "pasarela_client", _cliente_mp(mp))
    pago = client.post(
        "/api/v1/pagos",
        json=_cuerpo_pago(viaje_id, cliente_id),
        headers={"Idempotency-Key": f"idem-pre-reemb-{viaje_id}"},
    )
    assert pago.status_code == 201, pago.text

    res = client.post(
        f"/api/v1/pagos/{pago.json()['id']}/reembolsos",
        json={"motivo": "Viaje no realizado"},
        headers={"Idempotency-Key": f"idem-reemb-{viaje_id}"},
    )
    assert res.status_code == 201, res.text
    reintegro = mp.solicitudes[-1]
    assert reintegro.url.path == "/v1/payments/1001/refunds"
    assert mp.json_de(-1) == {}


def test_obtener_token_pasarela_activo_prefiere_predeterminado(client, db_session):
    cliente_id = str(uuid.uuid4())
    for token, ultimos, pred in (("tok_a", "1111", True), ("tok_b", "2222", False)):
        res = client.post(
            "/api/v1/medios-pago",
            json={
                "cliente_id": cliente_id,
                "tipo": "tarjeta",
                "token_pasarela": token,
                "ultimos_4": ultimos,
                "predeterminado": pred,
            },
        )
        assert res.status_code == 201, res.text
    assert medios_service.obtener_token_pasarela_activo(cliente_id, "tarjeta", db_session) == "tok_a"
    assert medios_service.obtener_token_pasarela_activo(cliente_id, "billetera_virtual", db_session) is None


# --------------------------------------------------------------------- webhook


def _firmar(data_id: str, request_id: str, ts: str = "1700000000") -> str:
    manifest = f"id:{data_id.lower()};request-id:{request_id};ts:{ts};"
    v1 = hmac.new(WEBHOOK_SECRET.encode(), manifest.encode(), hashlib.sha256).hexdigest()
    return f"ts={ts},v1={v1}"


def _pago_pendiente_con_mp(client, monkeypatch, mp: _MercadoPagoFalso) -> dict:
    cliente_id, viaje_id = _registrar_tarjeta_y_tarifa(client)
    monkeypatch.setattr(pagos_service, "pasarela_client", _cliente_mp(mp))
    res = client.post(
        "/api/v1/pagos",
        json=_cuerpo_pago(viaje_id, cliente_id),
        headers={"Idempotency-Key": f"idem-wh-{viaje_id}"},
    )
    assert res.status_code == 201, res.text
    assert res.json()["estado"] == "pendiente"
    return res.json()


def test_webhook_firma_invalida_devuelve_401(client, monkeypatch):
    monkeypatch.setattr(settings, "MP_WEBHOOK_SECRET", WEBHOOK_SECRET)
    res = client.post(
        f"{RUTA_WEBHOOK}?data.id=123&type=payment",
        json={"type": "payment", "data": {"id": "123"}},
        headers={"x-signature": "ts=1700000000,v1=deadbeef", "x-request-id": "req-1"},
    )
    assert res.status_code == 401
    assert res.headers["content-type"].startswith("application/problem+json")


def test_webhook_firma_valida_aprueba_pago_y_es_idempotente(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "MP_WEBHOOK_SECRET", WEBHOOK_SECRET)
    mp = _MercadoPagoFalso("in_process")
    pago = _pago_pendiente_con_mp(client, monkeypatch, mp)
    mp.pagos[pago["referencia_externa"]]["status"] = "approved"

    data_id = pago["referencia_externa"]
    headers = {"x-signature": _firmar(data_id, "req-ok"), "x-request-id": "req-ok"}
    url = f"{RUTA_WEBHOOK}?data.id={data_id}&type=payment"

    primera = client.post(url, json={"type": "payment", "data": {"id": data_id}}, headers=headers)
    assert primera.status_code == 200, primera.text
    assert primera.json() == {"procesado": True, "estado": "aprobado", "pago_id": pago["id"]}

    segunda = client.post(url, json={"type": "payment", "data": {"id": data_id}}, headers=headers)
    assert segunda.status_code == 200
    assert segunda.json()["estado"] == "aprobado"

    db_session.expire_all()
    aprobaciones = db_session.scalars(
        select(MovimientoPago).where(
            MovimientoPago.pago_id == pago["id"], MovimientoPago.tipo == "aprobacion"
        )
    ).all()
    assert len(aprobaciones) == 1
    assert db_session.get(PagoContrato, pago["id"]).estado == "aprobado"


def test_webhook_pendiente_e_ignorados(client, monkeypatch):
    monkeypatch.setattr(settings, "MP_WEBHOOK_SECRET", "")
    mp = _MercadoPagoFalso("in_process")
    pago = _pago_pendiente_con_mp(client, monkeypatch, mp)

    pendiente = client.post(
        f"{RUTA_WEBHOOK}?data.id={pago['referencia_externa']}&type=payment",
        json={"type": "payment"},
    )
    assert pendiente.status_code == 200
    assert pendiente.json() == {"procesado": False, "estado": "pendiente", "pago_id": pago["id"]}

    otro = client.post(f"{RUTA_WEBHOOK}?data.id=9&type=merchant_order", json={})
    assert otro.status_code == 200
    assert otro.json()["procesado"] is False


def test_webhook_rechazado_marca_pago_rechazado(client, monkeypatch):
    monkeypatch.setattr(settings, "MP_WEBHOOK_SECRET", "")
    mp = _MercadoPagoFalso("in_process")
    pago = _pago_pendiente_con_mp(client, monkeypatch, mp)
    mp.pagos[pago["referencia_externa"]]["status"] = "rejected"

    res = client.post(
        f"{RUTA_WEBHOOK}?data.id={pago['referencia_externa']}&type=payment", json={}
    )
    assert res.status_code == 200
    assert res.json()["estado"] == "rechazado"


# ---------------------------------------------------------------------- RNF-19


def test_token_no_aparece_en_respuestas_ni_logs(client, monkeypatch):
    token = "mp|card_tok_secreto_999|visa"
    cliente_id, viaje_id = _registrar_tarjeta_y_tarifa(client, token=token)
    monkeypatch.setattr(pagos_service, "pasarela_client", _cliente_mp(_MercadoPagoFalso()))

    pago = client.post(
        "/api/v1/pagos",
        json=_cuerpo_pago(viaje_id, cliente_id),
        headers={"Idempotency-Key": f"idem-rnf19-{viaje_id}"},
    )
    medios = client.get("/api/v1/medios-pago", params={"cliente_id": cliente_id})
    assert pago.status_code == 201
    assert medios.status_code == 200
    assert "card_tok_secreto_999" not in pago.text
    assert "card_tok_secreto_999" not in medios.text
    assert ACCESS_TOKEN not in pago.text

    assert ACCESS_TOKEN not in redactar_texto_sensible(f"Authorization: Bearer {ACCESS_TOKEN}")
    assert "APP_USR-" not in redactar_texto_sensible("clave APP_USR-1234567890-abcdef")

    record = logging.LogRecord("m7", logging.INFO, __file__, 1, f"token {ACCESS_TOKEN}", None, None)
    record.mp_access_token = ACCESS_TOKEN
    record.token_pasarela = token
    salida = JsonLogFormatter().format(record)
    assert ACCESS_TOKEN not in salida
    assert "card_tok_secreto_999" not in salida


def test_contrato_openapi_mantiene_26_operaciones_oficiales_y_oculta_webhook_mp():
    ruta = Path(__file__).resolve().parent.parent / "docs" / "openapi.yml"
    contrato = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    metodos = {"get", "post", "put", "patch", "delete"}
    operaciones = [
        op["operationId"]
        for path, item in contrato["paths"].items()
        if path.startswith("/api/v1") or path in ("/health", "/ready")
        for metodo, op in item.items()
        if metodo in metodos and "operationId" in op
    ]
    assert "/api/v1/pagos/webhooks/mercadopago" not in contrato["paths"]
    assert "/api/v1/pagos/webhooks/pasarela" in contrato["paths"]
    assert len(operaciones) == len(set(operaciones))
    assert len(operaciones) == 26
