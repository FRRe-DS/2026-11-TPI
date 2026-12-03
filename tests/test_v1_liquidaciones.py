"""Tests unitarios para el dominio Liquidaciones y Saldos /api/v1/liquidaciones/... (Etapa 4)."""
import uuid
from datetime import date, datetime, timedelta

from app.models.pagos import PagoContrato


def _crear_pago_aprobado_directo(
    db_session,
    beneficiario_id: str,
    monto: float,
    metodo: str = "efectivo",
    monto_reembolsado: float = 0.0,
    estado: str = "aprobado",
) -> str:
    pago = PagoContrato(
        id=str(uuid.uuid4()),
        concepto="viaje",
        viaje_id=str(uuid.uuid4()),
        cliente_id=str(uuid.uuid4()),
        beneficiario_id=beneficiario_id,
        monto=monto,
        monto_reembolsado=monto_reembolsado,
        moneda="ARS",
        metodo=metodo,
        estado=estado,
        creado_en=datetime.now(),
        actualizado_en=datetime.now(),
    )
    db_session.add(pago)
    db_session.commit()
    return pago.id


def test_generar_liquidacion_calculo_contrato_y_transferencia(client, db_session):
    beneficiario_id = str(uuid.uuid4())
    # Ejemplo exacto del contrato: tarjeta 10.000 + efectivo 5.000
    # bruto=15.000, comision(20%)=3.000, efectivo=5.000, neto=7.000
    p1 = _crear_pago_aprobado_directo(db_session, beneficiario_id, 10000.0, metodo="tarjeta")
    p2 = _crear_pago_aprobado_directo(db_session, beneficiario_id, 5000.0, metodo="efectivo")

    hoy = date.today().isoformat()

    # Saldo antes de liquidar
    res_saldo_0 = client.get(f"/api/v1/liquidaciones/saldos/{beneficiario_id}")
    assert res_saldo_0.status_code == 200
    assert res_saldo_0.json()["saldo_pendiente_liquidar"] == 15000.0
    assert res_saldo_0.json()["liquidado_pendiente_transferir"] == 0.0
    assert res_saldo_0.json()["total_transferido"] == 0.0

    # Generar liquidación
    res_liq = client.post(
        "/api/v1/liquidaciones",
        json={
            "beneficiario_id": beneficiario_id,
            "periodo_desde": hoy,
            "periodo_hasta": hoy,
        },
    )
    assert res_liq.status_code == 201
    liq = res_liq.json()
    liq_id = liq["id"]
    assert res_liq.headers["Location"] == f"/api/v1/liquidaciones/{liq_id}"
    assert set(liq["pago_ids"]) == {p1, p2}
    assert liq["monto_bruto"] == 15000.0
    assert liq["comision_plataforma"] == 3000.0
    assert liq["cobrado_en_efectivo"] == 5000.0
    assert liq["monto_neto"] == 7000.0
    assert liq["estado"] == "pendiente"

    # Saldo con liquidación pendiente
    res_saldo_1 = client.get(f"/api/v1/liquidaciones/saldos/{beneficiario_id}")
    assert res_saldo_1.json()["saldo_pendiente_liquidar"] == 0.0
    assert res_saldo_1.json()["liquidado_pendiente_transferir"] == 7000.0

    # Listar y consultar por ID
    res_list = client.get(f"/api/v1/liquidaciones?beneficiario_id={beneficiario_id}")
    assert res_list.status_code == 200
    assert res_list.json()["total_elementos"] == 1

    assert client.get(f"/api/v1/liquidaciones/{liq_id}").status_code == 200

    # Transferir -> 200
    res_tr = client.post(
        f"/api/v1/liquidaciones/{liq_id}/transferencia",
        json={"referencia_transferencia": "TRF-2026-0001"},
    )
    assert res_tr.status_code == 200
    assert res_tr.json()["estado"] == "transferida"
    assert res_tr.json()["referencia_transferencia"] == "TRF-2026-0001"

    # Segundo intento de transferencia o anulación -> 409
    res_tr_dup = client.post(
        f"/api/v1/liquidaciones/{liq_id}/transferencia",
        json={"referencia_transferencia": "TRF-2026-0002"},
    )
    assert res_tr_dup.status_code == 409

    res_anul_409 = client.post(f"/api/v1/liquidaciones/{liq_id}/anulacion")
    assert res_anul_409.status_code == 409

    # Saldo final transferido
    res_saldo_2 = client.get(f"/api/v1/liquidaciones/saldos/{beneficiario_id}")
    assert res_saldo_2.json()["liquidado_pendiente_transferir"] == 0.0
    assert res_saldo_2.json()["total_transferido"] == 7000.0


def test_anulacion_libera_pagos_para_nueva_liquidacion(client, db_session):
    beneficiario_id = str(uuid.uuid4())
    _crear_pago_aprobado_directo(db_session, beneficiario_id, 5000.0, metodo="efectivo")
    hoy = date.today().isoformat()

    # Solo efectivo -> bruto 5000, comision 1000, efectivo 5000, neto -1000
    res_liq = client.post(
        "/api/v1/liquidaciones",
        json={
            "beneficiario_id": beneficiario_id,
            "periodo_desde": hoy,
            "periodo_hasta": hoy,
        },
    )
    assert res_liq.status_code == 201
    assert res_liq.json()["monto_neto"] == -1000.0
    liq_id = res_liq.json()["id"]

    # Anular (sin cuerpo)
    res_anul = client.post(f"/api/v1/liquidaciones/{liq_id}/anulacion")
    assert res_anul.status_code == 200
    assert res_anul.json()["estado"] == "anulada"

    # El pago quedó libre y se puede volver a liquidar
    res_liq2 = client.post(
        "/api/v1/liquidaciones",
        json={
            "beneficiario_id": beneficiario_id,
            "periodo_desde": hoy,
            "periodo_hasta": hoy,
        },
    )
    assert res_liq2.status_code == 201


def test_validaciones_periodo_y_sin_pagos_422_y_saldo_en_cero(client):
    beneficiario_id = str(uuid.uuid4())
    hoy = date.today()
    ayer = hoy - timedelta(days=1)

    # Saldo sin pagos -> todos en 0
    res_saldo = client.get(f"/api/v1/liquidaciones/saldos/{beneficiario_id}")
    assert res_saldo.status_code == 200
    assert res_saldo.json()["saldo_pendiente_liquidar"] == 0.0

    # periodo_hasta < periodo_desde -> 422
    res_per = client.post(
        "/api/v1/liquidaciones",
        json={
            "beneficiario_id": beneficiario_id,
            "periodo_desde": hoy.isoformat(),
            "periodo_hasta": ayer.isoformat(),
        },
    )
    assert res_per.status_code == 422

    # Sin pagos -> 422
    res_vacio = client.post(
        "/api/v1/liquidaciones",
        json={
            "beneficiario_id": beneficiario_id,
            "periodo_desde": hoy.isoformat(),
            "periodo_hasta": hoy.isoformat(),
        },
    )
    assert res_vacio.status_code == 422
