"""
Tests unitarios del publicador de eventos hacia M8 (Notificaciones y Comprobantes)
en el exchange `movilidad.eventos` con formato estricto `EventoEntrada` (camelCase).

Valida:
- Cada campo exacto en camelCase y `additionalProperties: false` en todos los niveles.
- Las 4 routing keys: `pago.capturado`, `reintegro.registrado`, `pago.fallido`,
  `liquidacion.transferida`.
- Propiedades AMQP: exchange `movilidad.eventos`, tipo `topic`, duradero,
  `delivery_mode=2`, `content_type="application/json"`, `app_id="m7-tarifas-pagos-liquidaciones"`.
- Caso `reservaId` sin `viajeId` (cargo por cancelación de reserva): omite `viajeId`.
- Coexistencia con el exchange interno `transporte.eventos` sin romper tests/CI/E2E.
"""
from datetime import date
import json
import re
from typing import Any, Dict
from unittest.mock import MagicMock, patch
import uuid

from pika.exceptions import AMQPConnectionError
import pytest

from app.core.config import settings
from app.core.rabbitmq import (
    APP_ID_M7,
    CLAVES_PERMITIDAS_DESTINATARIO_M8,
    CLAVES_PERMITIDAS_DETALLE_M8,
    CLAVES_PERMITIDAS_EVENTO_M8,
    CLAVES_PERMITIDAS_IMPORTE_M8,
    ROUTING_KEYS_M8,
    crear_evento_m8,
    limpiar_eventos_en_memoria,
    obtener_eventos_en_memoria,
    obtener_eventos_m8_en_memoria,
    publicar_evento_m8,
)

ISO_UTC_REGEX = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")
MONEDA_REGEX = re.compile(r"^[A-Z]{3}$")


def _validar_contrato_evento_entrada(body: Dict[str, Any]) -> None:
    """Valida el contrato estricto EventoEntrada (additionalProperties: false en M8)."""
    claves_raiz = set(body.keys())
    assert claves_raiz.issubset(CLAVES_PERMITIDAS_EVENTO_M8), (
        f"Campos desconocidos en EventoEntrada: {claves_raiz - CLAVES_PERMITIDAS_EVENTO_M8}"
    )

    # Obligatorios en raíz
    for obligatorio in ("eventoId", "tipo", "origen", "ocurridoEn", "destinatarios"):
        assert obligatorio in body, f"Falta campo obligatorio '{obligatorio}'"

    assert uuid.UUID(body["eventoId"])
    assert body["tipo"] in ROUTING_KEYS_M8
    assert body["origen"] == "M7"
    assert ISO_UTC_REGEX.match(body["ocurridoEn"])

    # anyOf: al menos uno de viajeId / reservaId / pagoId (y nunca None)
    referencias = [k for k in ("viajeId", "reservaId", "pagoId") if k in body]
    assert len(referencias) >= 1, "Debe incluir al menos uno de viajeId, reservaId o pagoId"
    for ref in referencias:
        assert body[ref] is not None
        assert uuid.UUID(body[ref])

    # Destinatarios (1 a 5, additionalProperties: false)
    destinatarios = body["destinatarios"]
    assert isinstance(destinatarios, list)
    assert 1 <= len(destinatarios) <= 5
    for dest in destinatarios:
        claves_dest = set(dest.keys())
        assert claves_dest.issubset(CLAVES_PERMITIDAS_DESTINATARIO_M8), (
            f"Campos desconocidos en Destinatario: {claves_dest - CLAVES_PERMITIDAS_DESTINATARIO_M8}"
        )
        assert uuid.UUID(dest["usuarioId"])
        assert dest["rol"] in ("CLIENTE", "CONDUCTOR")
        assert all(v is not None for v in dest.values())

    # Detalle (opcional, additionalProperties: false)
    if "detalle" in body:
        detalle = body["detalle"]
        assert isinstance(detalle, dict)
        claves_det = set(detalle.keys())
        assert claves_det.issubset(CLAVES_PERMITIDAS_DETALLE_M8), (
            f"Campos desconocidos en DetalleEvento: {claves_det - CLAVES_PERMITIDAS_DETALLE_M8}"
        )
        assert all(v is not None for v in detalle.values())
        if "importe" in detalle:
            importe = detalle["importe"]
            assert set(importe.keys()) == CLAVES_PERMITIDAS_IMPORTE_M8
            assert isinstance(importe["monto"], (int, float))
            assert importe["monto"] >= 0
            assert MONEDA_REGEX.match(importe["moneda"])


def _crear_tarifa_final(client, viaje_id: str) -> float:
    res = client.post(
        f"/api/v1/tarifas/viajes/{viaje_id}/tarifa-final",
        json={
            "tipo_vehiculo": "auto",
            "distancia_real_km": 6.0,
            "duracion_real_min": 12.0,
        },
    )
    assert res.status_code == 201, res.text
    return float(res.json()["desglose"]["total"])


def test_publicador_m8_envia_amqp_exacto_para_las_4_routing_keys():
    """Verifica exchange movilidad.eventos, 4 routing_key, app_id, persistencia y camelCase."""
    mock_channel = MagicMock()
    mock_conn = MagicMock()
    mock_conn.is_open = True
    mock_conn.channel.return_value = mock_channel

    casos = [
        ("PAGO_CAPTURADO", "pago.capturado", "CLIENTE"),
        ("REINTEGRO_REGISTRADO", "reintegro.registrado", "CLIENTE"),
        ("PAGO_FALLIDO", "pago.fallido", "CLIENTE"),
        ("LIQUIDACION_TRANSFERIDA", "liquidacion.transferida", "CONDUCTOR"),
    ]

    prev_enabled = settings.RABBITMQ_ENABLED
    try:
        settings.RABBITMQ_ENABLED = True
        with patch("pika.BlockingConnection", return_value=mock_conn):
            for tipo, expected_rk, rol in casos:
                mock_channel.reset_mock()
                pago_id = str(uuid.uuid4())
                viaje_id = str(uuid.uuid4()) if tipo != "LIQUIDACION_TRANSFERIDA" else None
                usuario_id = str(uuid.uuid4())

                ok = publicar_evento_m8(
                    tipo=tipo,
                    pago_id=pago_id,
                    viaje_id=viaje_id,
                    destinatarios=[{"usuarioId": usuario_id, "rol": rol}],
                    monto=2450.5,
                    moneda="ARS",
                    motivo="Motivo de prueba" if tipo != "PAGO_CAPTURADO" else None,
                    idempotency_key=f"idemp-{tipo}-{pago_id}",
                    correlation_id="req-m8-test-01",
                )
                assert ok is True

                mock_channel.exchange_declare.assert_called_once_with(
                    exchange="movilidad.eventos",
                    exchange_type="topic",
                    durable=True,
                )
                assert mock_channel.basic_publish.call_count == 1
                kwargs = mock_channel.basic_publish.call_args.kwargs
                assert kwargs["exchange"] == "movilidad.eventos"
                assert kwargs["routing_key"] == expected_rk

                props = kwargs["properties"]
                assert props.content_type == "application/json"
                assert props.delivery_mode == 2
                assert props.app_id == APP_ID_M7
                assert props.headers == {"X-Request-Id": "req-m8-test-01"}

                body = json.loads(kwargs["body"])
                _validar_contrato_evento_entrada(body)
                assert props.message_id == body["eventoId"]
                assert body["tipo"] == tipo
                assert body["pagoId"] == pago_id
                assert body["destinatarios"] == [{"usuarioId": usuario_id, "rol": rol}]
                assert body["detalle"]["importe"] == {"monto": 2450.5, "moneda": "ARS"}
                if viaje_id is None:
                    assert "viajeId" not in body
                else:
                    assert body["viajeId"] == viaje_id
    finally:
        settings.RABBITMQ_ENABLED = prev_enabled


def test_crear_evento_m8_rechaza_campos_desconocidos_y_degrada_sin_broker():
    """Rechaza campos fuera de EventoEntrada y degrada elegantemente si RabbitMQ está caído."""
    usuario_id = str(uuid.uuid4())
    pago_id = str(uuid.uuid4())

    # Tipo desconocido
    with pytest.raises(ValueError):
        crear_evento_m8(
            tipo="EVENTO_INVENTADO",
            pago_id=pago_id,
            destinatarios=[{"usuarioId": usuario_id, "rol": "CLIENTE"}],
        )

    # Falta viajeId / reservaId / pagoId
    with pytest.raises(ValueError):
        crear_evento_m8(
            tipo="PAGO_CAPTURADO",
            destinatarios=[{"usuarioId": usuario_id, "rol": "CLIENTE"}],
        )

    # Campo desconocido en destinatario (M8 tiene additionalProperties: false)
    with pytest.raises(ValueError):
        crear_evento_m8(
            tipo="PAGO_CAPTURADO",
            pago_id=pago_id,
            destinatarios=[
                {"usuarioId": usuario_id, "rol": "CLIENTE", "cliente_id": usuario_id}
            ],
        )

    # Idempotencia: misma idempotency_key genera el mismo eventoId UUID
    ev1 = crear_evento_m8(
        tipo="PAGO_CAPTURADO",
        pago_id=pago_id,
        destinatarios=[{"usuarioId": usuario_id, "rol": "CLIENTE"}],
        idempotency_key="clave-repetida-1",
    )
    ev2 = crear_evento_m8(
        tipo="PAGO_CAPTURADO",
        pago_id=pago_id,
        destinatarios=[{"usuarioId": usuario_id, "rol": "CLIENTE"}],
        idempotency_key="clave-repetida-1",
    )
    assert ev1["eventoId"] == ev2["eventoId"]

    # Degradación elegante si broker cae
    prev_enabled = settings.RABBITMQ_ENABLED
    try:
        settings.RABBITMQ_ENABLED = True
        with patch("pika.BlockingConnection", side_effect=AMQPConnectionError("offline")):
            ok = publicar_evento_m8(
                tipo="PAGO_CAPTURADO",
                pago_id=pago_id,
                destinatarios=[{"usuarioId": usuario_id, "rol": "CLIENTE"}],
                monto=1000.0,
            )
            assert ok is False
    finally:
        settings.RABBITMQ_ENABLED = prev_enabled


def test_pago_efectivo_y_webhook_aprobado_emiten_pago_capturado_a_m8(client):
    """POST /api/v1/pagos (efectivo) y webhook aprobado emiten PAGO_CAPTURADO a movilidad.eventos."""
    limpiar_eventos_en_memoria()
    cliente_id = str(uuid.uuid4())
    conductor_id = str(uuid.uuid4())

    # 1. Pago en efectivo (aprobado en el acto)
    viaje_ef = str(uuid.uuid4())
    total_ef = _crear_tarifa_final(client, viaje_ef)
    res_ef = client.post(
        "/api/v1/pagos",
        headers={"Idempotency-Key": f"ef-{uuid.uuid4()}"},
        json={
            "viaje_id": viaje_ef,
            "cliente_id": cliente_id,
            "beneficiario_id": conductor_id,
            "monto": total_ef,
            "metodo": "efectivo",
        },
    )
    assert res_ef.status_code == 201, res_ef.text
    pago_ef = res_ef.json()

    # Se mantiene el evento interno en transporte.eventos
    internos = [e for e in obtener_eventos_en_memoria() if e["event_type"] == "pago.aprobado"]
    assert len(internos) == 1

    # Y se emite EventoEntrada en movilidad.eventos
    m8_events = obtener_eventos_m8_en_memoria()
    assert len(m8_events) == 1
    pub_ef = m8_events[0]
    assert pub_ef["exchange"] == "movilidad.eventos"
    assert pub_ef["routing_key"] == "pago.capturado"
    assert pub_ef["app_id"] == APP_ID_M7
    assert pub_ef["content_type"] == "application/json"
    assert pub_ef["delivery_mode"] == 2
    _validar_contrato_evento_entrada(pub_ef["body"])
    assert pub_ef["body"]["tipo"] == "PAGO_CAPTURADO"
    assert pub_ef["body"]["pagoId"] == pago_ef["id"]
    assert pub_ef["body"]["viajeId"] == viaje_ef
    assert "reservaId" not in pub_ef["body"]
    assert pub_ef["body"]["destinatarios"] == [{"usuarioId": cliente_id, "rol": "CLIENTE"}]
    assert pub_ef["body"]["detalle"] == {"importe": {"monto": total_ef, "moneda": "ARS"}}

    # 2. Pago con tarjeta (queda pendiente -> NO emite todavía; luego webhook aprobado -> emite)
    limpiar_eventos_en_memoria()
    viaje_tar = str(uuid.uuid4())
    total_tar = _crear_tarifa_final(client, viaje_tar)
    res_tar = client.post(
        "/api/v1/pagos",
        headers={"Idempotency-Key": f"tar-{uuid.uuid4()}"},
        json={
            "viaje_id": viaje_tar,
            "cliente_id": cliente_id,
            "beneficiario_id": conductor_id,
            "monto": total_tar,
            "metodo": "tarjeta",
        },
    )
    assert res_tar.status_code == 201, res_tar.text
    pago_tar = res_tar.json()
    assert obtener_eventos_m8_en_memoria() == []

    prev_wh = settings.WEBHOOK_PASARELA_SECRET
    try:
        settings.WEBHOOK_PASARELA_SECRET = "clave-webhook-m8-test"
        res_wh = client.post(
            "/api/v1/pagos/webhooks/pasarela",
            headers={"X-Webhook-Secret": "clave-webhook-m8-test"},
            json={
                "pago_id": pago_tar["id"],
                "estado": "aprobado",
                "referencia_externa": "ext-m8-001",
            },
        )
        assert res_wh.status_code == 200, res_wh.text
    finally:
        settings.WEBHOOK_PASARELA_SECRET = prev_wh

    m8_wh = obtener_eventos_m8_en_memoria()
    assert len(m8_wh) == 1
    assert m8_wh[0]["routing_key"] == "pago.capturado"
    assert m8_wh[0]["app_id"] == APP_ID_M7
    _validar_contrato_evento_entrada(m8_wh[0]["body"])
    assert m8_wh[0]["body"]["pagoId"] == pago_tar["id"]
    assert m8_wh[0]["body"]["viajeId"] == viaje_tar


def test_webhook_rechazado_emite_pago_fallido_a_m8(client):
    """Webhook con estado=rechazado emite PAGO_FALLIDO con routing_key pago.fallido."""
    limpiar_eventos_en_memoria()
    viaje_id = str(uuid.uuid4())
    cliente_id = str(uuid.uuid4())
    conductor_id = str(uuid.uuid4())
    total = _crear_tarifa_final(client, viaje_id)

    res_pago = client.post(
        "/api/v1/pagos",
        headers={"Idempotency-Key": f"rech-{uuid.uuid4()}"},
        json={
            "viaje_id": viaje_id,
            "cliente_id": cliente_id,
            "beneficiario_id": conductor_id,
            "monto": total,
            "metodo": "tarjeta",
        },
    )
    assert res_pago.status_code == 201, res_pago.text
    pago_id = res_pago.json()["id"]

    prev_wh = settings.WEBHOOK_PASARELA_SECRET
    try:
        settings.WEBHOOK_PASARELA_SECRET = "clave-webhook-m8-test"
        res_wh = client.post(
            "/api/v1/pagos/webhooks/pasarela",
            headers={"X-Webhook-Secret": "clave-webhook-m8-test"},
            json={
                "pago_id": pago_id,
                "estado": "rechazado",
                "referencia_externa": "ext-rech-001",
            },
        )
        assert res_wh.status_code == 200, res_wh.text
    finally:
        settings.WEBHOOK_PASARELA_SECRET = prev_wh

    m8_events = obtener_eventos_m8_en_memoria()
    assert len(m8_events) == 1
    pub = m8_events[0]
    assert pub["exchange"] == "movilidad.eventos"
    assert pub["routing_key"] == "pago.fallido"
    assert pub["app_id"] == APP_ID_M7
    _validar_contrato_evento_entrada(pub["body"])
    assert pub["body"]["tipo"] == "PAGO_FALLIDO"
    assert pub["body"]["pagoId"] == pago_id
    assert pub["body"]["viajeId"] == viaje_id
    assert pub["body"]["destinatarios"] == [{"usuarioId": cliente_id, "rol": "CLIENTE"}]
    assert pub["body"]["detalle"]["importe"] == {"monto": total, "moneda": "ARS"}
    assert "motivo" in pub["body"]["detalle"]


def test_cargo_cancelacion_reserva_sin_viaje_emite_reservaId_sin_viajeId(client):
    """Un cargo por cancelación de reserva (sin viajeId) emite reservaId y omite viajeId."""
    limpiar_eventos_en_memoria()
    cliente_id = str(uuid.uuid4())
    reserva_ok = str(uuid.uuid4())
    reserva_rech = str(uuid.uuid4())

    res_cargo_ok = client.post(
        "/api/v1/cargos-cancelacion",
        headers={"Idempotency-Key": f"cargo-res-ok-{uuid.uuid4()}"},
        json={
            "reserva_id": reserva_ok,
            "cliente_id": cliente_id,
            "tipo_vehiculo": "auto",
            "metodo": "tarjeta",
            "motivo": "Cancelación tardía de reserva",
        },
    )
    assert res_cargo_ok.status_code == 201, res_cargo_ok.text
    cargo_ok = res_cargo_ok.json()
    assert cargo_ok["viaje_id"] is None
    assert cargo_ok["reserva_id"] == reserva_ok

    res_cargo_rech = client.post(
        "/api/v1/cargos-cancelacion",
        headers={"Idempotency-Key": f"cargo-res-rech-{uuid.uuid4()}"},
        json={
            "reserva_id": reserva_rech,
            "cliente_id": cliente_id,
            "tipo_vehiculo": "moto",
            "metodo": "billetera_virtual",
            "motivo": "No show de reserva",
        },
    )
    assert res_cargo_rech.status_code == 201, res_cargo_rech.text
    cargo_rech = res_cargo_rech.json()

    prev_wh = settings.WEBHOOK_PASARELA_SECRET
    try:
        settings.WEBHOOK_PASARELA_SECRET = "clave-webhook-m8-test"
        r1 = client.post(
            "/api/v1/pagos/webhooks/pasarela",
            headers={"X-Webhook-Secret": "clave-webhook-m8-test"},
            json={
                "pago_id": cargo_ok["id"],
                "estado": "aprobado",
                "referencia_externa": "ext-cargo-ok",
            },
        )
        assert r1.status_code == 200, r1.text

        r2 = client.post(
            "/api/v1/pagos/webhooks/pasarela",
            headers={"X-Webhook-Secret": "clave-webhook-m8-test"},
            json={
                "pago_id": cargo_rech["id"],
                "estado": "rechazado",
                "referencia_externa": "ext-cargo-rech",
            },
        )
        assert r2.status_code == 200, r2.text
    finally:
        settings.WEBHOOK_PASARELA_SECRET = prev_wh

    m8_events = obtener_eventos_m8_en_memoria()
    assert len(m8_events) == 2

    ev_aprob = m8_events[0]
    assert ev_aprob["routing_key"] == "pago.capturado"
    assert ev_aprob["app_id"] == APP_ID_M7
    _validar_contrato_evento_entrada(ev_aprob["body"])
    assert ev_aprob["body"]["reservaId"] == reserva_ok
    assert ev_aprob["body"]["pagoId"] == cargo_ok["id"]
    assert "viajeId" not in ev_aprob["body"]

    ev_rech = m8_events[1]
    assert ev_rech["routing_key"] == "pago.fallido"
    assert ev_rech["app_id"] == APP_ID_M7
    _validar_contrato_evento_entrada(ev_rech["body"])
    assert ev_rech["body"]["reservaId"] == reserva_rech
    assert ev_rech["body"]["pagoId"] == cargo_rech["id"]
    assert "viajeId" not in ev_rech["body"]


def test_reembolso_v1_emite_reintegro_registrado_a_m8(client):
    """POST /api/v1/pagos/{id}/reembolsos emite REINTEGRO_REGISTRADO con routing_key reintegro.registrado."""
    limpiar_eventos_en_memoria()
    viaje_id = str(uuid.uuid4())
    cliente_id = str(uuid.uuid4())
    conductor_id = str(uuid.uuid4())
    total = _crear_tarifa_final(client, viaje_id)

    res_pago = client.post(
        "/api/v1/pagos",
        headers={"Idempotency-Key": f"p-reemb-{uuid.uuid4()}"},
        json={
            "viaje_id": viaje_id,
            "cliente_id": cliente_id,
            "beneficiario_id": conductor_id,
            "monto": total,
            "metodo": "efectivo",
        },
    )
    assert res_pago.status_code == 201, res_pago.text
    pago_id = res_pago.json()["id"]

    limpiar_eventos_en_memoria()
    res_reemb = client.post(
        f"/api/v1/pagos/{pago_id}/reembolsos",
        headers={"Idempotency-Key": f"reemb-{uuid.uuid4()}"},
        json={"monto": 250.0, "motivo": "Ajuste por desvío en ruta"},
    )
    assert res_reemb.status_code == 201, res_reemb.text

    # Mantiene evento interno
    internos = [e for e in obtener_eventos_en_memoria() if e["event_type"] == "pago.reintegrado"]
    assert len(internos) == 1

    # Y emite EventoEntrada a movilidad.eventos
    m8_events = obtener_eventos_m8_en_memoria()
    assert len(m8_events) == 1
    pub = m8_events[0]
    assert pub["exchange"] == "movilidad.eventos"
    assert pub["routing_key"] == "reintegro.registrado"
    assert pub["app_id"] == APP_ID_M7
    _validar_contrato_evento_entrada(pub["body"])
    assert pub["body"]["tipo"] == "REINTEGRO_REGISTRADO"
    assert pub["body"]["pagoId"] == pago_id
    assert pub["body"]["viajeId"] == viaje_id
    assert pub["body"]["destinatarios"] == [{"usuarioId": cliente_id, "rol": "CLIENTE"}]
    assert pub["body"]["detalle"] == {
        "motivo": "Ajuste por desvío en ruta",
        "importe": {"monto": 250.0, "moneda": "ARS"},
    }


def test_liquidacion_transferida_emite_evento_m8_para_conductor(client):
    """POST /api/v1/liquidaciones/{id}/transferencia emite LIQUIDACION_TRANSFERIDA sin campos desconocidos."""
    limpiar_eventos_en_memoria()
    viaje_id = str(uuid.uuid4())
    cliente_id = str(uuid.uuid4())
    conductor_id = str(uuid.uuid4())
    total = _crear_tarifa_final(client, viaje_id)

    res_pago = client.post(
        "/api/v1/pagos",
        headers={"Idempotency-Key": f"p-liq-{uuid.uuid4()}"},
        json={
            "viaje_id": viaje_id,
            "cliente_id": cliente_id,
            "beneficiario_id": conductor_id,
            "monto": total,
            "metodo": "tarjeta",
        },
    )
    assert res_pago.status_code == 201, res_pago.text
    pago_id = res_pago.json()["id"]

    prev_wh = settings.WEBHOOK_PASARELA_SECRET
    try:
        settings.WEBHOOK_PASARELA_SECRET = "clave-webhook-m8-test"
        res_wh = client.post(
            "/api/v1/pagos/webhooks/pasarela",
            headers={"X-Webhook-Secret": "clave-webhook-m8-test"},
            json={
                "pago_id": pago_id,
                "estado": "aprobado",
                "referencia_externa": "ext-liq-ok",
            },
        )
        assert res_wh.status_code == 200, res_wh.text
    finally:
        settings.WEBHOOK_PASARELA_SECRET = prev_wh

    hoy = date.today().isoformat()
    res_liq = client.post(
        "/api/v1/liquidaciones",
        json={
            "beneficiario_id": conductor_id,
            "periodo_desde": hoy,
            "periodo_hasta": hoy,
        },
    )
    assert res_liq.status_code == 201, res_liq.text
    liq = res_liq.json()

    limpiar_eventos_en_memoria()
    res_transf = client.post(
        f"/api/v1/liquidaciones/{liq['id']}/transferencia",
        json={"referencia_transferencia": "TRF-2026-0099"},
    )
    assert res_transf.status_code == 200, res_transf.text

    # Mantiene evento interno en transporte.eventos
    internos = [
        e for e in obtener_eventos_en_memoria() if e["event_type"] == "liquidacion.transferida"
    ]
    assert len(internos) == 1

    # Y emite EventoEntrada estricto a movilidad.eventos
    m8_events = obtener_eventos_m8_en_memoria()
    assert len(m8_events) == 1
    pub = m8_events[0]
    assert pub["exchange"] == "movilidad.eventos"
    assert pub["routing_key"] == "liquidacion.transferida"
    assert pub["app_id"] == APP_ID_M7
    _validar_contrato_evento_entrada(pub["body"])
    assert pub["body"]["tipo"] == "LIQUIDACION_TRANSFERIDA"
    assert pub["body"]["pagoId"] == pago_id
    assert "liquidacionId" not in pub["body"]
    assert pub["body"]["destinatarios"] == [{"usuarioId": conductor_id, "rol": "CONDUCTOR"}]
    assert pub["body"]["detalle"]["importe"] == {
        "monto": float(liq["monto_neto"]),
        "moneda": "ARS",
    }
    assert "TRF-2026-0099" in pub["body"]["detalle"]["motivo"]
