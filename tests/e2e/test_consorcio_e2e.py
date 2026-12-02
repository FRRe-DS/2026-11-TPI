"""
Pruebas End-to-End Distribuidas del Consorcio (RNF-07).

Valida la integración real entre contenedores sobre la misma red Docker (sin TestClient,
sin SQLite y sin fakeredis):
1. M1 (Keycloak): tokens JWT reales RS256 para cliente, conductor, operador y servicio
   (`m7-tarifas`) con `AUTH_DISABLED=false` (401, 403 y 200/201).
2. M4 (Ubicación) + M7 + Redis real: estimación de tarifa por coordenadas consultando
   M4 vía `ClienteHttpResiliente` y verificación de caché real en Redis (`m7_redis`).
3. M9 (Reservas) + M7 + M8: creación de reserva real en M9 (cotizando en M7 -> M4),
   validación de `reserva_id` en cargos de cancelación (422 si no existe, 201 si existe)
   y recepción asíncrona del evento en M8.
4. M6 (Viajes) -> RabbitMQ (`m6.events`) -> `m7_consumer` (`m7.trips`) -> MySQL real:
   finalización (`TripCompleted`) y cancelación con penalidad (`TripCancelled`) de viajes
   reales procesados de forma asíncrona por el worker de M7.
5. M7 -> RabbitMQ (`transporte.eventos`) -> M8 (Comprobantes/Notificaciones):
   aprobación por webhook y liquidación de haberes generando comprobantes y notificaciones
   verificables por HTTP en M8.
6. Trazabilidad extremo a extremo: propagación de `X-Correlation-ID` entre contenedores.
"""
from datetime import date
import os
import time
from typing import Any, Callable, Dict, Optional
import uuid

import httpx
import pytest
import redis

BASE_URL = os.getenv("E2E_BASE_URL", "").rstrip("/")
KEYCLOAK_URL = os.getenv("E2E_KEYCLOAK_URL", "").rstrip("/")
M4_URL = os.getenv("E2E_M4_URL", "").rstrip("/")
M6_URL = os.getenv("E2E_M6_URL", "").rstrip("/")
M8_URL = os.getenv("E2E_M8_URL", "").rstrip("/")
M9_URL = os.getenv("E2E_M9_URL", "").rstrip("/")
REDIS_HOST = os.getenv("E2E_REDIS_HOST", "localhost")
REDIS_PORT = int(os.getenv("E2E_REDIS_PORT", "6379"))
WEBHOOK_SECRET = os.getenv("WEBHOOK_PASARELA_SECRET", "e2e-webhook-secret")
M7_CLIENT_ID = os.getenv("M7_CLIENT_ID", "m7-tarifas")
M7_CLIENT_SECRET = os.getenv("M7_CLIENT_SECRET", "m7-dev-secret")

CLIENTE_ID = "11111111-1111-4111-8111-111111111111"
CONDUCTOR_ID = "22222222-2222-4222-8222-222222222222"

CONSORCIO_ACTIVO = all([BASE_URL, KEYCLOAK_URL, M4_URL, M6_URL, M8_URL, M9_URL])

pytestmark = pytest.mark.skipif(
    not CONSORCIO_ACTIVO,
    reason="Variables E2E del consorcio (E2E_BASE_URL, E2E_KEYCLOAK_URL, E2E_M4_URL..M9_URL) no definidas",
)


def _pedir_token_password(client_id: str, username: str, cred_val: str) -> str:
    url = f"{KEYCLOAK_URL}/realms/ds-2026-realm/protocol/openid-connect/token"
    with httpx.Client(timeout=10.0) as kc:
        resp = kc.post(
            url,
            data={
                "grant_type": "password",
                "client_id": client_id,
                "username": username,
                "password": cred_val,
            },
        )
        resp.raise_for_status()
        return str(resp.json()["access_token"])


def _pedir_token_servicio() -> str:
    url = f"{KEYCLOAK_URL}/realms/ds-2026-realm/protocol/openid-connect/token"
    with httpx.Client(timeout=10.0) as kc:
        resp = kc.post(
            url,
            data={
                "grant_type": "client_credentials",
                "client_id": M7_CLIENT_ID,
                "client_secret": M7_CLIENT_SECRET,
            },
        )
        resp.raise_for_status()
        return str(resp.json()["access_token"])


def _esperar_condicion(
    fn: Callable[[], Optional[Any]],
    timeout_s: float = 15.0,
    intervalo_s: float = 0.4,
    descripcion: str = "condición asíncrona",
) -> Any:
    limite = time.monotonic() + timeout_s
    ultimo_error: Optional[Exception] = None
    while time.monotonic() < limite:
        try:
            valor = fn()
            if valor:
                return valor
        except Exception as exc:
            ultimo_error = exc
        time.sleep(intervalo_s)
    detalle_err = f" (último error: {ultimo_error})" if ultimo_error else ""
    pytest.fail(f"Timeout ({timeout_s}s) esperando {descripcion}{detalle_err}")


@pytest.fixture(scope="module")
def tokens() -> Dict[str, str]:
    cred = os.getenv("E2E_USER_CREDENTIALS", "e2e-pass-123")
    return {
        "cliente": _pedir_token_password("m7-pruebas-cliente", "cliente-e2e", cred),
        "conductor": _pedir_token_password("m7-pruebas-conductor", "conductor-e2e", cred),
        "operador": _pedir_token_password("m7-pruebas", "operador-e2e", cred),
        "servicio": _pedir_token_servicio(),
    }


def test_1_seguridad_real_keycloak_roles_y_scopes(tokens: Dict[str, str]):
    """Verifica 401 sin token, 403 por alcance/rol/propiedad y 200 con JWT reales de M1."""
    with httpx.Client(base_url=BASE_URL, timeout=10.0) as anon:
        r_health = anon.get("/health")
        assert r_health.status_code == 200

        r_401 = anon.get("/api/v1/tarifas/reglas")
        assert r_401.status_code == 401
        assert r_401.headers["content-type"].startswith("application/problem+json")

    hdr_cliente = {"Authorization": f"Bearer {tokens['cliente']}"}
    hdr_conductor = {"Authorization": f"Bearer {tokens['conductor']}"}
    hdr_operador = {"Authorization": f"Bearer {tokens['operador']}"}

    with httpx.Client(base_url=BASE_URL, timeout=10.0) as http:
        # Cliente puede leer reglas de tarifa pero NO crearlas (403 insufficient_scope)
        r_reglas_ok = http.get("/api/v1/tarifas/reglas", headers=hdr_cliente)
        assert r_reglas_ok.status_code == 200

        r_crear_403 = http.post(
            "/api/v1/tarifas/reglas",
            json={
                "tipo_vehiculo": "auto",
                "tarifa_base": 600.0,
                "precio_por_km": 160.0,
                "precio_por_minuto": 55.0,
                "tarifa_minima": 900.0,
                "cargo_cancelacion": 450.0,
                "activa": False,
            },
            headers=hdr_cliente,
        )
        assert r_crear_403.status_code == 403

        # Cliente NO puede consultar pagos de otro cliente (RF-1.3 propiedad del recurso)
        otro_cliente = str(uuid.uuid4())
        r_ajeno_403 = http.get(
            f"/api/v1/pagos?cliente_id={otro_cliente}", headers=hdr_cliente
        )
        assert r_ajeno_403.status_code == 403

        # Conductor puede ver su propio saldo pero NO el de otro conductor
        r_saldo_propio = http.get(
            f"/api/v1/liquidaciones/saldos/{CONDUCTOR_ID}", headers=hdr_conductor
        )
        assert r_saldo_propio.status_code == 200

        r_saldo_ajeno = http.get(
            f"/api/v1/liquidaciones/saldos/{uuid.uuid4()}", headers=hdr_conductor
        )
        assert r_saldo_ajeno.status_code == 403

        # Operador sí puede consultar cualquier listado administrativo
        r_op_ok = http.get("/api/v1/pagos", headers=hdr_operador)
        assert r_op_ok.status_code == 200


def test_2_estimacion_con_m4_ubicacion_y_cache_redis_real(tokens: Dict[str, str]):
    """Consulta una ruta real en M4 y verifica cálculo + cacheo en el contenedor m7_redis."""
    corr_id = f"corr-m4-{uuid.uuid4()}"
    hdr_cliente = {
        "Authorization": f"Bearer {tokens['cliente']}",
        "X-Correlation-ID": corr_id,
    }
    coords = {
        "origen_lat": -27.4514,
        "origen_lng": -58.9867,
        "destino_lat": -27.4692,
        "destino_lng": -58.9912,
    }

    with httpx.Client(timeout=10.0) as http:
        r_m4 = http.get(
            f"{M4_URL}/api/v1/rutas/estimacion",
            params={**coords, "tipo_vehiculo": "auto"},
            headers=hdr_cliente,
        )
        assert r_m4.status_code == 200, r_m4.text
        assert r_m4.headers.get("X-Correlation-ID") == corr_id
        ruta_m4 = r_m4.json()
        dist_km = float(ruta_m4["distancia_km"])
        dur_min = float(ruta_m4["duracion_min"])

        r_est = http.post(
            f"{BASE_URL}/api/v1/tarifas/estimaciones",
            json={"tipo_vehiculo": "auto", **coords},
            headers=hdr_cliente,
        )
        assert r_est.status_code == 200, r_est.text
        assert r_est.headers.get("X-Correlation-ID") == corr_id
        desglose = r_est.json()["desglose"]

        esperado = round(max(500.0 + round(150.0 * dist_km, 2) + round(50.0 * dur_min, 2), 800.0), 2)
        assert desglose["total"] == esperado

    # Verificar directamente en el contenedor Redis real que la regla y la ruta quedaron cacheadas
    r_cli = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, db=0, decode_responses=True)
    clave_regla = "m7:v1:tarifas:regla_activa:auto"
    clave_ruta = (
        f"m7:v1:rutas:auto:{coords['origen_lat']:.4f}:{coords['origen_lng']:.4f}"
        f":{coords['destino_lat']:.4f}:{coords['destino_lng']:.4f}"
    )
    val_regla = r_cli.get(clave_regla)
    val_ruta = r_cli.get(clave_ruta)
    ttl_ruta = r_cli.ttl(clave_ruta)
    assert val_regla is not None
    assert val_ruta is not None
    assert ttl_ruta > 0


def test_3_reserva_real_en_m9_cargo_cancelacion_y_evento_en_m8(tokens: Dict[str, str]):
    """Crea una reserva en M9 (cotizada en M7->M4), aplica cargo en M7 y valida evento en M8."""
    corr_id = f"corr-m9-{uuid.uuid4()}"
    hdr_servicio = {
        "Authorization": f"Bearer {tokens['servicio']}",
        "X-Correlation-ID": corr_id,
    }

    with httpx.Client(timeout=10.0) as http:
        # 1. Reserva inexistente en M9 debe ser rechazada con 422 por M7
        r_inex = http.post(
            f"{BASE_URL}/api/v1/cargos-cancelacion",
            json={
                "reserva_id": str(uuid.uuid4()),
                "cliente_id": CLIENTE_ID,
                "tipo_vehiculo": "auto",
                "motivo": "Reserva inexistente",
            },
            headers={**hdr_servicio, "Idempotency-Key": f"idem-inex-{uuid.uuid4()}"},
        )
        assert r_inex.status_code == 422

        # 2. Crear reserva real en M9 con coordenadas (M9 -> M7 -> M4)
        r_res = http.post(
            f"{M9_URL}/api/v1/reservas",
            json={
                "cliente_id": CLIENTE_ID,
                "tipo_vehiculo": "auto",
                "origen_lat": -27.4514,
                "origen_lng": -58.9867,
                "destino_lat": -27.4692,
                "destino_lng": -58.9912,
            },
            headers=hdr_servicio,
        )
        assert r_res.status_code == 201, r_res.text
        reserva = r_res.json()
        reserva_id = reserva["id"]
        assert reserva["estimacion"] is not None
        assert reserva["estimacion"]["moneda"] == "ARS"

        # 3. Cancelar reserva en M9 y ejecutar cargo por cancelación en M7
        r_canc_m9 = http.post(
            f"{M9_URL}/api/v1/reservas/{reserva_id}/cancelar", headers=hdr_servicio
        )
        assert r_canc_m9.status_code == 200

        r_cargo = http.post(
            f"{BASE_URL}/api/v1/cargos-cancelacion",
            json={
                "reserva_id": reserva_id,
                "cliente_id": CLIENTE_ID,
                "tipo_vehiculo": "auto",
                "motivo": "Cancelación tardía de reserva confirmada",
            },
            headers={**hdr_servicio, "Idempotency-Key": f"idem-res-{uuid.uuid4()}"},
        )
        assert r_cargo.status_code == 201, r_cargo.text
        cargo = r_cargo.json()
        pago_cargo_id = cargo["id"]
        assert cargo["reserva_id"] == reserva_id
        assert cargo["monto"] == 400.0

        # 4. M8 debe haber recibido cargo_cancelacion.registrado vía RabbitMQ con correlation_id
        def _buscar_comprobante_cargo() -> Optional[Dict[str, Any]]:
            resp = http.get(
                f"{M8_URL}/api/v1/comprobantes/pagos/{pago_cargo_id}",
                headers=hdr_servicio,
            )
            return resp.json() if resp.status_code == 200 else None

        comp = _esperar_condicion(
            _buscar_comprobante_cargo,
            descripcion="comprobante de cargo_cancelacion en M8",
        )
        assert comp["reserva_id"] == reserva_id
        assert comp["evento_origen"] == "cargo_cancelacion.registrado"
        assert comp["correlation_id"] == corr_id


def test_4_flujo_asincrono_completo_m6_rabbitmq_m7_consumer_y_m8(tokens: Dict[str, str]):
    """
    Valida el circuito distribuido completo:
    M6 (TripCompleted) -> RabbitMQ (m6.events) -> m7_consumer (m7.trips) -> MySQL
    -> Webhook Pasarela -> RabbitMQ (transporte.eventos) -> M8 (Comprobantes/Notificaciones)
    + Liquidación de haberes al conductor y trazabilidad X-Correlation-ID.
    """
    corr_viaje = f"corr-e2e-viaje-{uuid.uuid4()}"
    hdr_cliente = {
        "Authorization": f"Bearer {tokens['cliente']}",
        "X-Correlation-ID": corr_viaje,
    }
    hdr_operador = {
        "Authorization": f"Bearer {tokens['operador']}",
        "X-Correlation-ID": corr_viaje,
    }
    hdr_conductor = {
        "Authorization": f"Bearer {tokens['conductor']}",
        "X-Correlation-ID": corr_viaje,
    }

    with httpx.Client(timeout=10.0) as http:
        # 1. El cliente registra su tarjeta predeterminada en M7
        r_mp = http.post(
            f"{BASE_URL}/api/v1/medios-pago",
            json={
                "cliente_id": CLIENTE_ID,
                "tipo": "tarjeta",
                "token_pasarela": f"tok-consorcio-{uuid.uuid4().hex[:10]}",
                "ultimos_4": "1111",
                "alias": "Tarjeta Consorcio E2E",
                "predeterminado": True,
            },
            headers=hdr_cliente,
        )
        assert r_mp.status_code == 201, r_mp.text

        # 2. Crear y finalizar viaje real en M6 -> publica TripCompleted en exchange m6.events
        r_viaje = http.post(
            f"{M6_URL}/api/v1/viajes",
            json={
                "cliente_id": CLIENTE_ID,
                "beneficiario_id": CONDUCTOR_ID,
                "tipo_vehiculo": "auto",
                "metodo": "tarjeta",
            },
            headers=hdr_operador,
        )
        assert r_viaje.status_code == 201, r_viaje.text
        viaje_id = r_viaje.json()["id"]

        r_fin = http.post(
            f"{M6_URL}/api/v1/viajes/{viaje_id}/finalizar",
            json={"distancia_km": 10.0, "duracion_segundos": 1200, "metodo": "tarjeta"},
            headers=hdr_operador,
        )
        assert r_fin.status_code == 200, r_fin.text
        assert r_fin.headers.get("X-Correlation-ID") == corr_viaje

        # 3. Esperar a que m7_consumer procese TripCompleted desde la cola m7.trips
        def _obtener_pago_creado() -> Optional[Dict[str, Any]]:
            r_tf = http.get(
                f"{BASE_URL}/api/v1/tarifas/viajes/{viaje_id}/tarifa-final",
                headers=hdr_cliente,
            )
            if r_tf.status_code != 200:
                return None
            r_pg = http.get(
                f"{BASE_URL}/api/v1/pagos",
                params={"viaje_id": viaje_id, "cliente_id": CLIENTE_ID},
                headers=hdr_cliente,
            )
            if r_pg.status_code != 200 or r_pg.json()["total_elementos"] == 0:
                return None
            return {
                "tarifa_final": r_tf.json(),
                "pago": r_pg.json()["items"][0],
            }

        procesado = _esperar_condicion(
            _obtener_pago_creado,
            descripcion="TarifaFinal y Pago persistidos por m7_consumer tras TripCompleted",
        )
        assert procesado["tarifa_final"]["desglose"]["total"] == 3000.0
        pago = procesado["pago"]
        pago_id = pago["id"]
        assert pago["metodo"] == "tarjeta"
        assert pago["estado"] == "pendiente"

        # 4. Aprobar el pago vía webhook de pasarela -> M7 publica pago.aprobado -> M8 genera comprobante
        corr_pago = f"corr-e2e-wh-{uuid.uuid4()}"
        r_wh = http.post(
            f"{BASE_URL}/api/v1/pagos/webhooks/pasarela",
            json={
                "referencia_externa": f"ext-consorcio-{uuid.uuid4().hex[:8]}",
                "pago_id": pago_id,
                "estado": "aprobado",
            },
            headers={
                "X-Webhook-Secret": WEBHOOK_SECRET,
                "X-Correlation-ID": corr_pago,
            },
        )
        assert r_wh.status_code == 200, r_wh.text
        assert r_wh.json()["estado"] == "aprobado"

        def _buscar_comprobante_pago() -> Optional[Dict[str, Any]]:
            resp = http.get(
                f"{M8_URL}/api/v1/comprobantes/pagos/{pago_id}",
                headers=hdr_operador,
            )
            return resp.json() if resp.status_code == 200 else None

        comprobante = _esperar_condicion(
            _buscar_comprobante_pago,
            descripcion="comprobante generado en M8 tras pago.aprobado",
        )
        assert comprobante["pago_id"] == pago_id
        assert comprobante["evento_origen"] == "pago.aprobado"
        assert comprobante["estado"] == "emitido"
        assert comprobante["correlation_id"] == corr_pago

        # 5. Generar y transferir liquidación al conductor -> M7 publica eventos -> M8 los consume
        corr_liq = f"corr-e2e-liq-{uuid.uuid4()}"
        hoy = date.today().isoformat()
        r_liq = http.post(
            f"{BASE_URL}/api/v1/liquidaciones",
            json={
                "beneficiario_id": CONDUCTOR_ID,
                "periodo_desde": hoy,
                "periodo_hasta": hoy,
            },
            headers={**hdr_operador, "X-Correlation-ID": corr_liq},
        )
        assert r_liq.status_code == 201, r_liq.text
        liq = r_liq.json()
        liq_id = liq["id"]
        assert pago_id in liq["pago_ids"]

        r_tr = http.post(
            f"{BASE_URL}/api/v1/liquidaciones/{liq_id}/transferencia",
            json={"referencia_transferencia": f"CBU-{uuid.uuid4().hex[:8]}"},
            headers={**hdr_operador, "X-Correlation-ID": corr_liq},
        )
        assert r_tr.status_code == 200, r_tr.text
        assert r_tr.json()["estado"] == "transferida"

        # El conductor autenticado consulta su saldo actualizado
        r_saldo = http.get(
            f"{BASE_URL}/api/v1/liquidaciones/saldos/{CONDUCTOR_ID}",
            headers=hdr_conductor,
        )
        assert r_saldo.status_code == 200, r_saldo.text
        assert r_saldo.json()["total_transferido"] >= 2400.0

        def _buscar_eventos_liquidacion_m8() -> Optional[Dict[str, Any]]:
            resp = http.get(
                f"{M8_URL}/api/v1/notificaciones",
                params={"liquidacion_id": liq_id},
                headers=hdr_operador,
            )
            if resp.status_code != 200:
                return None
            tipos = {it["event_type"] for it in resp.json()["items"]}
            if {"liquidacion.generada", "liquidacion.transferida"} <= tipos:
                return resp.json()
            return None

        notifs = _esperar_condicion(
            _buscar_eventos_liquidacion_m8,
            descripcion="notificaciones liquidacion.generada y liquidacion.transferida en M8",
        )
        correlaciones = {it["correlation_id"] for it in notifs["items"]}
        assert corr_liq in correlaciones

        # 6. Cancelación asíncrona de viaje en M6 con penalidad -> m7_consumer -> M8
        r_viaje_canc = http.post(
            f"{M6_URL}/api/v1/viajes",
            json={
                "cliente_id": CLIENTE_ID,
                "beneficiario_id": CONDUCTOR_ID,
                "tipo_vehiculo": "moto",
            },
            headers=hdr_operador,
        )
        assert r_viaje_canc.status_code == 201, r_viaje_canc.text
        viaje_canc_id = r_viaje_canc.json()["id"]

        corr_canc = f"corr-e2e-canc-{uuid.uuid4()}"
        r_canc = http.post(
            f"{M6_URL}/api/v1/viajes/{viaje_canc_id}/cancelar",
            json={"aplica_cargo": True, "motivo": "Cliente ausente en punto de encuentro"},
            headers={**hdr_operador, "X-Correlation-ID": corr_canc},
        )
        assert r_canc.status_code == 200, r_canc.text

        def _buscar_cargo_viaje_cancelado() -> Optional[Dict[str, Any]]:
            r_pg = http.get(
                f"{BASE_URL}/api/v1/pagos",
                params={"viaje_id": viaje_canc_id, "cliente_id": CLIENTE_ID},
                headers=hdr_cliente,
            )
            if r_pg.status_code == 200 and r_pg.json()["total_elementos"] > 0:
                return r_pg.json()["items"][0]
            return None

        cargo_async = _esperar_condicion(
            _buscar_cargo_viaje_cancelado,
            descripcion="cargo por cancelación registrado por m7_consumer tras TripCancelled",
        )
        assert cargo_async["concepto"] == "cargo_cancelacion"
        assert cargo_async["monto"] == 250.0
