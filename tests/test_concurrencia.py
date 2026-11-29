"""Tests de concurrencia a nivel de base de datos y bloqueos FOR UPDATE (RNF-08)."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from decimal import Decimal
import threading
import uuid

from fastapi import HTTPException
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.dialects import mysql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.db.session import Base
from app.models import Liquidacion, OperacionFinanciera, Pago, ParametroTarifa
from app.schemas.liquidaciones import LiquidacionRequest
from app.schemas.pagos import PagoAutorizarRequest, PagoCapturarRequest
from app.services import liquidaciones as liquidaciones_service
from app.services import pagos as pagos_service


def _crear_session_factory_en_archivo(tmp_path):
    """Crea una base SQLite en archivo con múltiples conexiones para pruebas multi-hilo."""
    db_file = tmp_path / "concurrencia_test.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False, "timeout": 15},
    )

    @event.listens_for(engine, "connect")
    def _configurar_sqlite(dbapi_conn, _):
        dbapi_conn.isolation_level = None
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=15000")
        cursor.close()

    @event.listens_for(engine, "begin")
    def _iniciar_inmediato(conn):
        conn.exec_driver_sql("BEGIN IMMEDIATE")

    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    with factory() as session:
        session.add_all(
            [
                ParametroTarifa(
                    tipo_vehiculo="auto",
                    base=Decimal("500.00"),
                    por_km=Decimal("150.00"),
                    por_min=Decimal("50.00"),
                    minima=Decimal("800.00"),
                    cargo_cancelacion=Decimal("400.00"),
                    comision_pct=Decimal("15.00"),
                ),
                ParametroTarifa(
                    tipo_vehiculo="moto",
                    base=Decimal("350.00"),
                    por_km=Decimal("100.00"),
                    por_min=Decimal("35.00"),
                    minima=Decimal("500.00"),
                    cargo_cancelacion=Decimal("250.00"),
                    comision_pct=Decimal("12.00"),
                ),
            ]
        )
        session.commit()
    return engine, factory


def test_consultas_criticas_usan_for_update_en_mysql():
    """Verifica que las consultas de bloqueo emitan SELECT ... FOR UPDATE en MySQL."""
    dialecto_mysql = mysql.dialect()
    ahora = datetime.now()

    sql_pago = str(
        pagos_service._query_bloquear_pago("pago-1").compile(dialect=dialecto_mysql)
    )
    sql_viaje = str(
        pagos_service._query_bloquear_pago_por_viaje("viaje-1").compile(
            dialect=dialecto_mysql
        )
    )
    sql_liq = str(
        liquidaciones_service._query_bloquear_liquidacion_solapada(
            "cond-1", ahora, ahora + timedelta(days=7)
        ).compile(dialect=dialecto_mysql)
    )
    sql_pagos_liq = str(
        liquidaciones_service._query_bloquear_pagos_pendientes_liquidacion(
            "cond-1", ahora, ahora + timedelta(days=7)
        ).compile(dialect=dialecto_mysql)
    )

    assert "FOR UPDATE" in sql_pago
    assert "FOR UPDATE" in sql_viaje
    assert "FOR UPDATE" in sql_liq
    assert "FOR UPDATE" in sql_pagos_liq


def test_doble_autorizacion_mismo_viaje_devuelve_409(client):
    viaje_id = f"viaje-{uuid.uuid4()}"
    cliente_id = str(uuid.uuid4())

    r1 = client.post(
        "/pagos/autorizar",
        json={
            "viaje_id": viaje_id,
            "cliente_id": cliente_id,
            "tipo_vehiculo": "auto",
            "monto_estimado": 2500.0,
            "idempotency_key": f"auth-1-{uuid.uuid4()}",
        },
    )
    assert r1.status_code == 200

    # Segundo intento para el mismo viaje con otra clave de idempotencia -> 409 RFC 9457
    r2 = client.post(
        "/pagos/autorizar",
        json={
            "viaje_id": viaje_id,
            "cliente_id": cliente_id,
            "tipo_vehiculo": "auto",
            "monto_estimado": 2500.0,
            "idempotency_key": f"auth-2-{uuid.uuid4()}",
        },
    )
    assert r2.status_code == 409
    assert r2.headers["content-type"].startswith("application/problem+json")
    assert r2.json()["detail"] == "M7_VIAJE_YA_TIENE_PAGO"


def test_doble_cancelacion_distinta_clave_devuelve_409(client):
    r_auth = client.post(
        "/pagos/autorizar",
        json={
            "viaje_id": f"viaje-{uuid.uuid4()}",
            "cliente_id": str(uuid.uuid4()),
            "tipo_vehiculo": "moto",
            "monto_estimado": 1200.0,
            "idempotency_key": f"auth-{uuid.uuid4()}",
        },
    )
    pago_id = r_auth.json()["pago"]["id"]

    r1 = client.post(
        "/pagos/cancelar",
        json={"pago_id": pago_id, "motivo": "Cancelación 1", "idempotency_key": f"canc-1-{uuid.uuid4()}"},
    )
    assert r1.status_code == 200

    r2 = client.post(
        "/pagos/cancelar",
        json={"pago_id": pago_id, "motivo": "Cancelación 2", "idempotency_key": f"canc-2-{uuid.uuid4()}"},
    )
    assert r2.status_code == 409
    assert r2.json()["detail"] == "M7_PAGO_ESTADO_NO_PERMITE_CANCELACION"


def test_reintegros_parciales_acumulados_no_superan_total(client):
    r_auth = client.post(
        "/pagos/autorizar",
        json={
            "viaje_id": f"viaje-{uuid.uuid4()}",
            "cliente_id": str(uuid.uuid4()),
            "tipo_vehiculo": "auto",
            "monto_estimado": 1000.0,
            "idempotency_key": f"auth-{uuid.uuid4()}",
        },
    )
    pago_id = r_auth.json()["pago"]["id"]
    client.post(
        "/pagos/capturar",
        json={"pago_id": pago_id, "monto_final": 1000.0, "idempotency_key": f"cap-{uuid.uuid4()}"},
    )

    # 1. Primer reintegro parcial de 600 -> queda saldo 400
    r1 = client.post(
        "/pagos/reintegrar",
        json={"pago_id": pago_id, "monto": 600.0, "idempotency_key": f"reint-1-{uuid.uuid4()}"},
    )
    assert r1.status_code == 200
    assert r1.json()["pago"]["estado"] == "reintegrado_parcial"

    # 2. Segundo reintegro por 500 supera el saldo disponible (400) -> 400
    r2 = client.post(
        "/pagos/reintegrar",
        json={"pago_id": pago_id, "monto": 500.0, "idempotency_key": f"reint-2-{uuid.uuid4()}"},
    )
    assert r2.status_code == 400
    assert r2.json()["detail"] == "M7_MONTO_REINTEGRO_INVALIDO"

    # 3. Reintegro del saldo restante (400) -> pasa a 'reintegrado'
    r3 = client.post(
        "/pagos/reintegrar",
        json={"pago_id": pago_id, "monto": 400.0, "idempotency_key": f"reint-3-{uuid.uuid4()}"},
    )
    assert r3.status_code == 200
    assert r3.json()["pago"]["estado"] == "reintegrado"

    # 4. Nuevo intento tras reintegro total -> 409
    r4 = client.post(
        "/pagos/reintegrar",
        json={"pago_id": pago_id, "monto": 10.0, "idempotency_key": f"reint-4-{uuid.uuid4()}"},
    )
    assert r4.status_code == 409
    assert r4.json()["detail"] == "M7_PAGO_YA_REINTEGRADO"


def test_liquidacion_vincula_pagos_y_bloquea_periodo_solapado(client, db_session):
    conductor_id = str(uuid.uuid4())
    r_auth = client.post(
        "/pagos/autorizar",
        json={
            "viaje_id": f"viaje-{uuid.uuid4()}",
            "cliente_id": str(uuid.uuid4()),
            "conductor_id": conductor_id,
            "tipo_vehiculo": "auto",
            "monto_estimado": 2000.0,
            "idempotency_key": f"auth-{uuid.uuid4()}",
        },
    )
    pago_id = r_auth.json()["pago"]["id"]
    client.post(
        "/pagos/capturar",
        json={"pago_id": pago_id, "monto_final": 2000.0, "idempotency_key": f"cap-{uuid.uuid4()}"},
    )

    ahora = datetime.now()
    desde = (ahora - timedelta(days=1)).isoformat(sep=" ")
    hasta = (ahora + timedelta(days=1)).isoformat(sep=" ")

    # Período invertido -> 400
    r_inv = client.post(
        "/liquidaciones",
        json={
            "conductor_id": conductor_id,
            "desde": hasta,
            "hasta": desde,
            "cantidad_viajes": 1,
            "bruto": 2000.0,
            "comision": 300.0,
            "neto": 1700.0,
            "idempotency_key": f"liq-inv-{uuid.uuid4()}",
        },
    )
    assert r_inv.status_code == 400
    assert r_inv.json()["detail"] == "M7_PERIODO_LIQUIDACION_INVALIDO"

    # Primera liquidación -> 200 y vincula el pago capturado
    r1 = client.post(
        "/liquidaciones",
        json={
            "conductor_id": conductor_id,
            "desde": desde,
            "hasta": hasta,
            "cantidad_viajes": 1,
            "bruto": 2000.0,
            "comision": 300.0,
            "neto": 1700.0,
            "idempotency_key": f"liq-1-{uuid.uuid4()}",
        },
    )
    assert r1.status_code == 200
    liq_id = r1.json()["liquidacion"]["id"]

    db_session.expire_all()
    pago_actualizado = db_session.scalar(select(Pago).where(Pago.id == pago_id))
    assert pago_actualizado.liquidacion_id == liq_id

    # Segunda liquidación solapada con distinta idempotency_key -> 409
    r2 = client.post(
        "/liquidaciones",
        json={
            "conductor_id": conductor_id,
            "desde": desde,
            "hasta": hasta,
            "cantidad_viajes": 1,
            "bruto": 2000.0,
            "comision": 300.0,
            "neto": 1700.0,
            "idempotency_key": f"liq-2-{uuid.uuid4()}",
        },
    )
    assert r2.status_code == 409
    assert r2.json()["detail"] == "M7_LIQUIDACION_PERIODO_SOLAPADO"


def test_capturas_concurrentes_solo_una_gana(tmp_path):
    """Simula 5 capturas simultáneas sobre el mismo pago con distintas claves."""
    engine, factory = _crear_session_factory_en_archivo(tmp_path)
    try:
        with factory() as s:
            res_auth = pagos_service.autorizar_pago(
                PagoAutorizarRequest(
                    viaje_id=f"viaje-conc-{uuid.uuid4()}",
                    cliente_id=str(uuid.uuid4()),
                    tipo_vehiculo="auto",
                    monto_estimado=3000.0,
                    idempotency_key=f"auth-{uuid.uuid4()}",
                ),
                s,
            )
            pago_id = res_auth["pago"]["id"]

        n_hilos = 5
        barrera = threading.Barrier(n_hilos)

        def intentar_captura(i: int):
            barrera.wait()
            with factory() as s:
                try:
                    resp = pagos_service.capturar_pago(
                        PagoCapturarRequest(
                            pago_id=pago_id,
                            monto_final=3000.0,
                            idempotency_key=f"cap-conc-{i}-{uuid.uuid4()}",
                        ),
                        s,
                    )
                    return ("ok", resp["mensaje"], None)
                except HTTPException as exc:
                    return ("error", exc.status_code, exc.detail)

        with ThreadPoolExecutor(max_workers=n_hilos) as pool:
            resultados = list(pool.map(intentar_captura, range(n_hilos)))

        exitosas = [r for r in resultados if r[0] == "ok"]
        conflictos = [r for r in resultados if r[0] == "error" and r[1] == 409]

        assert len(exitosas) == 1
        assert len(conflictos) == n_hilos - 1

        with factory() as s:
            cant_capturas = s.scalar(
                select(func.count(OperacionFinanciera.id)).where(
                    OperacionFinanciera.pago_id == pago_id,
                    OperacionFinanciera.tipo == "captura",
                )
            )
            assert cant_capturas == 1
    finally:
        engine.dispose()


def test_liquidaciones_concurrentes_misma_idempotency_key(tmp_path):
    """Simula múltiples solicitudes simultáneas con la misma idempotency_key en liquidaciones."""
    engine, factory = _crear_session_factory_en_archivo(tmp_path)
    try:
        conductor_id = str(uuid.uuid4())
        idem_key = f"liq-conc-{uuid.uuid4()}"
        n_hilos = 4
        barrera = threading.Barrier(n_hilos)

        def intentar_liquidar(_: int):
            barrera.wait()
            with factory() as s:
                resp = liquidaciones_service.crear_liquidacion(
                    LiquidacionRequest(
                        conductor_id=conductor_id,
                        desde="2026-11-01 00:00:00",
                        hasta="2026-11-07 23:59:59",
                        cantidad_viajes=3,
                        bruto=9000.0,
                        comision=1350.0,
                        neto=7650.0,
                        idempotency_key=idem_key,
                    ),
                    s,
                )
                return resp["liquidacion"]["id"]

        with ThreadPoolExecutor(max_workers=n_hilos) as pool:
            ids = list(pool.map(intentar_liquidar, range(n_hilos)))

        # Todas las llamadas devuelven la misma liquidación y solo hay 1 fila en DB
        assert len(set(ids)) == 1
        with factory() as s:
            total = s.scalar(
                select(func.count(Liquidacion.id)).where(
                    Liquidacion.idempotency_key == idem_key
                )
            )
            assert total == 1
    finally:
        engine.dispose()


def test_race_condition_integrity_error_en_autorizar_devuelve_idempotente(db_session, monkeypatch):
    """Si dos hilos insertan la misma idempotency_key simultáneamente, no devuelve 500."""
    idem_key = f"race-auth-{uuid.uuid4()}"
    viaje_id = f"viaje-race-{uuid.uuid4()}"
    cliente_id = str(uuid.uuid4())

    # Insertar primero el pago real como si otro worker hubiera ganado el commit
    primero = pagos_service.autorizar_pago(
        PagoAutorizarRequest(
            viaje_id=viaje_id,
            cliente_id=cliente_id,
            tipo_vehiculo="auto",
            monto_estimado=1500.0,
            idempotency_key=idem_key,
        ),
        db_session,
    )

    # Simular que el chequeo inicial no lo vio (race condition antes del commit)
    llamadas = {"count": 0}
    original_obtener = pagos_service._obtener_operacion_idempotente

    def obtener_con_race(db, key):
        llamadas["count"] += 1
        if llamadas["count"] == 1:
            return None
        return original_obtener(db, key)

    monkeypatch.setattr(pagos_service, "_obtener_operacion_idempotente", obtener_con_race)
    monkeypatch.setattr(
        pagos_service,
        "_query_bloquear_pago_por_viaje",
        lambda _: select(Pago).where(Pago.viaje_id == "inexistente-para-simular-race"),
    )

    original_commit = db_session.commit

    def commit_con_colision():
        raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed"))

    monkeypatch.setattr(db_session, "commit", commit_con_colision)
    try:
        segundo = pagos_service.autorizar_pago(
            PagoAutorizarRequest(
                viaje_id=viaje_id,
                cliente_id=cliente_id,
                tipo_vehiculo="auto",
                monto_estimado=1500.0,
                idempotency_key=idem_key,
            ),
            db_session,
        )
    finally:
        monkeypatch.setattr(db_session, "commit", original_commit)

    assert segundo["mensaje"] == "Operación ya procesada"
    assert segundo["pago"]["id"] == primero["pago"]["id"]
