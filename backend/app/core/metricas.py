"""
Métricas del Módulo 7 (OpenTelemetry).

Se registran con la API de OpenTelemetry. Cuando la app corre con `opentelemetry-instrument`
(como en la imagen Docker), se exportan por OTLP a Grafana junto con el resto de la telemetría.

1. m7.tarifas.estimaciones       Cantidad de estimaciones de tarifa, por tipo de vehículo y resultado.
2. m7.tarifas.calculo.duracion   Tiempo que tarda en calcularse una estimación de tarifa (ms).
3. m7.pagos.operaciones          Operaciones de pago (autorización, captura, cargo de cancelación,
                                 reintegro) por resultado: ok, idempotente o rechazado.
"""
import time
from functools import wraps

from fastapi import HTTPException
from opentelemetry import metrics

from app.core.trazabilidad import redactar_texto_sensible

_meter = metrics.get_meter("m7.tarifas-pagos")

estimaciones_tarifa = _meter.create_counter(
    "m7.tarifas.estimaciones",
    description="Estimaciones de tarifa solicitadas, por tipo de vehículo y resultado",
)

duracion_calculo_tarifa = _meter.create_histogram(
    "m7.tarifas.calculo.duracion",
    unit="ms",
    description="Tiempo de cálculo de una estimación de tarifa",
)

operaciones_pago = _meter.create_counter(
    "m7.pagos.operaciones",
    description="Operaciones de pago por tipo de operación y resultado",
)

llamadas_dependencias = _meter.create_counter(
    "m7.dependencias.llamadas",
    description="Llamadas HTTP salientes a dependencias externas por servicio y resultado",
)

reintentos_dependencias = _meter.create_counter(
    "m7.dependencias.reintentos",
    description="Reintentos realizados frente a fallos transitorios de dependencias externas",
)

aperturas_circuit_breaker = _meter.create_counter(
    "m7.dependencias.circuit_breaker.aperturas",
    description="Cantidad de veces que se abrió un Circuit Breaker por fallos consecutivos",
)


def medir_estimacion(fn):
    """Cuenta cada estimación de tarifa y mide cuánto tarda en calcularse."""

    @wraps(fn)
    def wrapper(datos, *args, **kwargs):
        inicio = time.perf_counter()
        atributos = {
            "tipo_vehiculo": redactar_texto_sensible(str(datos.tipo_vehiculo)).lower(),
            "resultado": "ok",
        }
        try:
            return fn(datos, *args, **kwargs)
        except HTTPException as exc:
            atributos["resultado"] = "datos_invalidos" if exc.status_code == 400 else "sin_parametros"
            raise
        except Exception:
            atributos["resultado"] = "error"
            raise
        finally:
            estimaciones_tarifa.add(1, atributos)
            duracion_calculo_tarifa.record((time.perf_counter() - inicio) * 1000, atributos)

    return wrapper


def medir_operacion_pago(operacion):
    """Cuenta cada operación de pago según termine bien, sea un reintento idempotente o se rechace."""

    def decorador(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                respuesta = fn(*args, **kwargs)
            except HTTPException as exc:
                operaciones_pago.add(
                    1,
                    {
                        "operacion": operacion,
                        "resultado": "rechazado",
                        "codigo": redactar_texto_sensible(str(exc.detail)),
                    },
                )
                raise
            except Exception as exc:
                codigo = (
                    "M7_DEPENDENCIA_NO_DISPONIBLE"
                    if getattr(exc, "status", None) == 503
                    else "M7_ERROR_INTERNO"
                )
                operaciones_pago.add(
                    1, {"operacion": operacion, "resultado": "error", "codigo": codigo}
                )
                raise
            # Los servicios responden "... ya procesada/registrado" o JSONResponse(200) cuando la idempotency_key se repite
            if isinstance(respuesta, dict):
                resultado = "idempotente" if " ya " in respuesta.get("mensaje", "") else "ok"
            else:
                resultado = (
                    "idempotente"
                    if getattr(respuesta, "status_code", None) == 200
                    else "ok"
                )
            operaciones_pago.add(1, {"operacion": operacion, "resultado": resultado, "codigo": "OK"})
            return respuesta

        return wrapper

    return decorador