import uuid
from unittest.mock import MagicMock
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.redis import (
    eliminar_clave,
    establecer_cliente_redis_para_tests,
    guardar_json,
    obtener_json,
    verificar_redis_salud,
)
from app.services.tarifas import (
    calcular_estimacion_tarifa,
    invalidar_cache_tarifas,
    obtener_todos_los_parametros,
)
from app.schemas.tarifas import EstimacionRequest

try:
    import fakeredis

    FAKEREDIS_DISPONIBLE = True
except ImportError:
    FAKEREDIS_DISPONIBLE = False


@pytest.fixture
def fake_redis():
    """Provee un cliente FakeRedis aislado para la prueba si la librería está instalada."""
    if not FAKEREDIS_DISPONIBLE:
        pytest.skip("fakeredis no está instalado en el entorno.")
    fake = fakeredis.FakeRedis(decode_responses=True)
    establecer_cliente_redis_para_tests(fake)
    try:
        yield fake
    finally:
        fake.flushall()
        establecer_cliente_redis_para_tests(None)


def test_guardar_y_obtener_json(fake_redis):
    assert guardar_json("m7:test:clave", {"monto": 1500.5, "moneda": "ARS"}, ttl=60)
    recuperado = obtener_json("m7:test:clave")
    assert recuperado is not None
    assert recuperado["monto"] == 1500.5
    assert recuperado["moneda"] == "ARS"

    # Eliminación
    assert eliminar_clave("m7:test:clave")
    assert obtener_json("m7:test:clave") is None


def test_cache_hit_parametros_tarifas(client, db_session, fake_redis):
    # 1. Primera consulta: Cache Miss -> consulta DB y guarda en Redis
    assert fake_redis.get("m7:tarifas:parametros:todos") is None
    res1 = client.get("/tarifas/parametros")
    assert res1.status_code == 200
    assert fake_redis.get("m7:tarifas:parametros:todos") is not None

    # 2. Segunda consulta: Cache Hit -> debe retornar lo cacheado
    res2 = client.get("/tarifas/parametros")
    assert res2.status_code == 200
    assert res2.json() == res1.json()

    # 3. Invalidación
    invalidar_cache_tarifas()
    assert fake_redis.get("m7:tarifas:parametros:todos") is None


def test_estimacion_tarifa_usa_cache(client, db_session, fake_redis):
    # 1. Consulta estimación para moto
    req = {"tipo_vehiculo": "moto", "distancia_km": 5.0, "tiempo_min": 10.0}
    res = client.post("/tarifas/estimar", json=req)
    assert res.status_code == 200
    # Verifica que la clave individual por vehículo quedó en caché
    assert fake_redis.get("m7:tarifas:parametro:moto") is not None

    # 2. Modificar el valor en caché para comprobar que la siguiente estimación lee de Redis
    cached = obtener_json("m7:tarifas:parametro:moto")
    cached["base"] = 999.0
    guardar_json("m7:tarifas:parametro:moto", cached, ttl=60)

    # 3. La estimación debe reflejar el valor desde caché
    res_cached = client.post("/tarifas/estimar", json=req)
    assert res_cached.status_code == 200
    # base(999) + por_km(100*5) + por_min(35*10) = 999 + 500 + 350 = 1849.0
    assert res_cached.json()["total"] == 1849.0


def test_idempotencia_fast_path_cache(client, db_session, fake_redis):
    cliente_id = str(uuid.uuid4())
    viaje_id = f"viaje-cache-{uuid.uuid4()}"
    idempotency_key = f"auth-cache-{uuid.uuid4()}"

    payload = {
        "viaje_id": viaje_id,
        "cliente_id": cliente_id,
        "conductor_id": str(uuid.uuid4()),
        "tipo_vehiculo": "auto",
        "monto_estimado": 2500.0,
        "idempotency_key": idempotency_key,
    }

    # 1. Primera autorización exitosa
    r1 = client.post("/pagos/autorizar", json=payload)
    assert r1.status_code == 200
    assert r1.json()["mensaje"] == "Pago autorizado"

    # Verificar que la respuesta quedó registrada en Redis
    clave_idemp = f"m7:idempotencia:{idempotency_key}"
    assert fake_redis.get(clave_idemp) is not None

    # 2. Reintento con misma clave de idempotencia -> debe responder desde caché
    r2 = client.post("/pagos/autorizar", json=payload)
    assert r2.status_code == 200
    assert r2.json()["mensaje"] == "Pago autorizado"
    assert r2.json()["pago"]["id"] == r1.json()["pago"]["id"]


def test_degradacion_elegante_cuando_redis_falla(db_session):
    # Simular un cliente Redis que arroja error de conexión
    mock_redis = MagicMock()
    mock_redis.get.side_effect = RedisConnectionError("Conexión rechazada")
    mock_redis.set.side_effect = RedisConnectionError("Conexión rechazada")
    mock_redis.ping.side_effect = RedisConnectionError("Conexión rechazada")

    establecer_cliente_redis_para_tests(mock_redis)
    try:
        # El healthcheck de Redis debe reportar False sin arrojar excepción
        assert verificar_redis_salud() is False

        # Las funciones de negocio deben degradar a base de datos sin fallar
        params = obtener_todos_los_parametros(db_session)
        assert len(params) >= 2

        estimacion = calcular_estimacion_tarifa(
            EstimacionRequest(tipo_vehiculo="auto", distancia_km=10.0, tiempo_min=20.0),
            db_session,
        )
        assert estimacion["total"] == 3000.0
    finally:
        establecer_cliente_redis_para_tests(None)
