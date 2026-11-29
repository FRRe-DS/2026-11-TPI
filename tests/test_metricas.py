"""Verifica que las tres métricas propias del módulo se registran con los atributos esperados."""
import uuid

from opentelemetry import metrics
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

_lector = InMemoryMetricReader()
metrics.set_meter_provider(MeterProvider(metric_readers=[_lector]))


def _puntos(nombre):
    datos = _lector.get_metrics_data()
    if datos is None:  # todavía no se registró ninguna medición
        return []
    for recurso in datos.resource_metrics:
        for alcance in recurso.scope_metrics:
            for metrica in alcance.metrics:
                if metrica.name == nombre:
                    return list(metrica.data.data_points)
    return []


def _valor(nombre, **atributos):
    """Suma (contadores) o cantidad de mediciones (histogramas) para esos atributos."""
    total = 0
    for punto in _puntos(nombre):
        if all(punto.attributes.get(k) == v for k, v in atributos.items()):
            total += punto.value if hasattr(punto, "value") else punto.count
    return total


def test_metricas_de_estimacion_de_tarifa(client):
    antes_ok = _valor("m7.tarifas.estimaciones", tipo_vehiculo="moto", resultado="ok")
    antes_inv = _valor("m7.tarifas.estimaciones", tipo_vehiculo="bici", resultado="datos_invalidos")
    antes_dur = _valor("m7.tarifas.calculo.duracion", tipo_vehiculo="moto")

    ok = client.post("/tarifas/estimar", json={"tipo_vehiculo": "moto", "distancia_km": 5, "tiempo_min": 10})
    invalida = client.post("/tarifas/estimar", json={"tipo_vehiculo": "bici", "distancia_km": 5, "tiempo_min": 10})

    assert ok.status_code == 200
    assert invalida.status_code == 400
    assert _valor("m7.tarifas.estimaciones", tipo_vehiculo="moto", resultado="ok") == antes_ok + 1
    assert _valor("m7.tarifas.estimaciones", tipo_vehiculo="bici", resultado="datos_invalidos") == antes_inv + 1
    assert _valor("m7.tarifas.calculo.duracion", tipo_vehiculo="moto") == antes_dur + 1


def test_metricas_de_operaciones_de_pago(client):
    def contar(resultado, operacion="autorizacion"):
        return _valor("m7.pagos.operaciones", operacion=operacion, resultado=resultado)

    antes = {r: contar(r) for r in ("ok", "idempotente", "rechazado")}
    antes_captura_rechazada = contar("rechazado", "captura")

    autorizacion = {
        "viaje_id": f"viaje-{uuid.uuid4()}",
        "cliente_id": str(uuid.uuid4()),
        "tipo_vehiculo": "auto",
        "monto_estimado": 1500.0,
        "idempotency_key": f"auth-{uuid.uuid4()}",
    }
    assert client.post("/pagos/autorizar", json=autorizacion).status_code == 200
    assert client.post("/pagos/autorizar", json=autorizacion).status_code == 200  # reintento
    rechazada = dict(autorizacion, idempotency_key=f"auth-{uuid.uuid4()}", medio_pago_id="no-existe")
    assert client.post("/pagos/autorizar", json=rechazada).status_code == 404
    captura = {"pago_id": "no-existe", "idempotency_key": f"cap-{uuid.uuid4()}"}
    assert client.post("/pagos/capturar", json=captura).status_code == 404

    assert contar("ok") == antes["ok"] + 1
    assert contar("idempotente") == antes["idempotente"] + 1
    assert contar("rechazado") == antes["rechazado"] + 1
    assert contar("rechazado", "captura") == antes_captura_rechazada + 1