# Política de Privacidad, Sanitización y Auditoría — M7 (RNF-19)

* **Módulo**: M7 — Tarifas, Pagos y Liquidaciones
* **Requerimientos cubiertos**: RNF-19 (Privacidad y protección de datos sensibles), RNF-14 (Trazabilidad), RNF-12 (Seguridad JWT), RF-7.2 (Medios de pago), RF-7.7 (Historial financiero)
* **Fecha**: 2026-12-01

---

## 1. Objetivo y Alcance

Establecer la política y los controles técnicos que garantizan que el microservicio **M7** conserve trazabilidad y auditabilidad de todas sus operaciones financieras **sin exponer ni filtrar datos sensibles o información personal identificable (PII)** en ninguna de sus superficies de salida:

1. **Logs estructurados en JSON** (stdout / Loki / Grafana).
2. **Respuestas de error RFC 9457** (`application/problem+json`).
3. **Respuestas HTTP de negocio** (especialmente `/api/v1/medios-pago`).
4. **Métricas OpenTelemetry exportadas hacia Prometheus** (nombres y etiquetas).

---

## 2. Clasificación de Datos Sensibles Protegidos

| Categoría | Claves / Patrones protegidos | Tratamiento en M7 |
| :--- | :--- | :--- |
| **Credenciales y secretos** | `password`, `passwd`, `secret`, `token`, `token_pasarela`, `access_token`, `refresh_token`, `authorization`, `api_key`, `x-webhook-secret`, `x_webhook_secret`, `webhook_secret`, `webhook_pasarela_secret` | Reemplazo obligatorio por `***` en logs y errores; nunca devueltos en respuestas HTTP. |
| **Datos financieros / bancarios** | `pan`, `card_number`, `numero_tarjeta`, `cvv`, `cvc`, `cbu`, `cvu` | Nunca almacenados como PAN (solo `token_pasarela` y `ultimos_4`); redactados como `***` ante cualquier intento de ingreso o registro. |
| **Datos personales (PII)** | `dni` (y prohibición de `cliente_id`, `conductor_id`, `beneficiario_id`, `email`, `sub` en etiquetas de métricas) | Redactado como `***` en logs/errores; excluido de etiquetas Prometheus/OTel. |
| **Patrones en texto libre** | Posibles números de tarjeta (13 a 19 dígitos, continuos o separados por espacios/guiones) y tokens JWT (`eyJ<header>.<payload>[.<firma>]`) | Redacción automática por expresiones regulares en mensajes, campos `extra`, tracebacks, detalles RFC 9457 y etiquetas dinámicas de métricas. |

---

## 3. Controles Técnicos Implementados

### 3.1. Logs Estructurados en JSON (`backend/app/core/trazabilidad.py`)

* **`CLAVES_SENSIBLES`**: conjunto inmutable (`frozenset`) ampliado para incluir explícitamente `token_pasarela`, `x-webhook-secret`, `x_webhook_secret`, `webhook_secret`, `webhook_pasarela_secret`, `cbu`, `cvu` y `dni`, además de las claves de autenticación y tarjetas ya existentes.
* **Redacción por regex en texto libre (`redactar_texto_sensible`)**:
  * `JWT_REGEX`: detecta tokens JWT (`eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)?`) y los reemplaza por `***`.
  * `TARJETA_REGEX`: detecta secuencias candidatas a PAN de 13 a 19 dígitos (continuas o separadas por espacio o guion) con límites `(?<![A-Za-z0-9-])` y `(?![A-Za-z0-9-])`, evitando falsos positivos en UUIDs, timestamps ISO 8601, importes y últimos 4 dígitos (`ultimos_4`).
* **Sanitización recursiva (`sanitizar_datos`)**: recorre diccionarios, listas, tuplas y cadenas aplicando máscara por clave (insensible a mayúsculas/minúsculas) y redacción por regex sobre cadenas.
* **`JsonLogFormatter.format`**: aplica `redactar_texto_sensible()` sobre `record.getMessage()` y sobre `self.formatException(record.exc_info)`, además de `sanitizar_datos()` sobre cada atributo en `extra`.

### 3.2. Respuestas de Error RFC 9457 (`backend/app/core/errors.py`)

* **`_sanitizar_errores_validacion`**: intercepta los errores de `RequestValidationError` (HTTP `422`) de Pydantic v2 antes de serializar el campo `input`. Si el campo reportado en `loc[-1]` pertenece a `CLAVES_SENSIBLES` (por ejemplo `token_pasarela`, `cbu`, `cvu`, `dni`, `x-webhook-secret`), reemplaza `input` por `***`; en el resto de los casos aplica `sanitizar_datos()` recursivamente.
* **`crear_respuesta_problema`**: pasa `detail` por `sanitizar_datos()` tras la codificación JSON, garantizando que ningún error `401`, `403`, `422` o `500` refleje secretos, JWT o números de tarjeta.
* **`general_exception_handler` y `sqlalchemy_exception_handler`**: devuelven mensajes genéricos (`500` / `503`) sin exponer stack traces, consultas SQL ni credenciales de conexión.

### 3.3. Contrato `/api/v1/medios-pago` (`backend/app/schemas/medios_pago.py`, `backend/app/services/medios_pago_v1.py`)

* **Minimización y tokenización**: solo se acepta `token_pasarela` (provisto por la pasarela externa) y `ultimos_4` (4 dígitos). El modelo `MedioPagoNuevoV1` utiliza `ConfigDict(extra="forbid")`, rechazando con `422` cualquier campo no autorizado como `numero_tarjeta`, `pan`, `cvv`, `cbu`, `cvu` o `dni`.
* **No exposición en respuestas**: el esquema de salida `MedioPagoV1` (y `PaginaMediosPagoV1`) omite por diseño `token_pasarela` en todas las operaciones (`POST`, `GET`, `PATCH`).
* **Control de propiedad y baja lógica**: `DELETE /api/v1/medios-pago/{medio_pago_id}` realiza baja lógica (`activo=False`) preservando el historial financiero (RF-7.7), y un usuario `CLIENTE` solo puede operar sobre sus propios medios (`verificar_dueno_recurso`).

### 3.4. Métricas OpenTelemetry / Prometheus (`backend/app/core/metricas.py`)

* Las métricas de negocio (`m7.tarifas.estimaciones`, `m7.tarifas.calculo.duracion`, `m7.pagos.operaciones`, `m7.dependencias.*`) utilizan exclusivamente etiquetas operativas de baja cardinalidad (`tipo_vehiculo`, `resultado`, `operacion`, `codigo`, `servicio`).
* Se aplica `redactar_texto_sensible()` sobre valores dinámicos (`tipo_vehiculo` y `codigo` en excepciones HTTP) antes de registrar puntos en OpenTelemetry, impidiendo que un cliente malicioso inyecte un PAN o un JWT en series temporales de Prometheus.
* No se incluyen identificadores personales (`cliente_id`, `conductor_id`, `beneficiario_id`, `sub`, `email`) ni credenciales en las etiquetas.

### 3.5. Trazabilidad y Auditoría Permitida (RF-7.7 / RNF-14)

Para mantener trazabilidad de extremo a extremo sin comprometer privacidad, se registran únicamente identificadores técnicos y metadatos operativos:
* Correlación: `correlation_id`, `request_id`, `viaje_id`, `reserva_id`, `trace_id`, `span_id`.
* Operación HTTP: `http_method`, `http_path`, `status_code`, `duration_ms`.
* Persistencia auditable: registros inmutables de `operaciones_financieras` y `movimientos_pago` con `idempotency_key`, montos, estados y marcas de tiempo.

---

## 4. Evidencias de Verificación

### 4.1. Suite Automatizada de Privacidad y Auditoría

Implementada en [`tests/test_privacidad_auditoria.py`](../tests/test_privacidad_auditoria.py):

| Test | Superficie auditada | Qué verifica |
| :--- | :--- | :--- |
| `test_claves_sensibles_ampliadas_redactadas_en_logs_json` | Logs JSON (`extra` plano y anidado) | Redacción de `token_pasarela`, `x-webhook-secret`, `cbu`, `cvu` y `dni` (respetando campos no sensibles como `alias` y `ultimos_4`). |
| `test_redaccion_regex_tarjetas_y_jwt_en_texto_libre_y_excepciones` | Logs JSON (`message`, `extra` y `exception`) | Redacción por regex de PAN (13, 15, 16 y 19 dígitos, continuos, con espacios y con guiones) y JWT (`eyJ...`), sin falsos positivos sobre UUIDs, timestamps ni importes. |
| `test_sanitizar_datos_maneja_tuplas_y_cadenas` | Helper `sanitizar_datos` | Sanitización de tuplas, cadenas sueltas y estructuras mixtas. |
| `test_errores_rfc9457_nunca_filtran_datos_sensibles` | Errores RFC 9457 (`422` y `401`) | Validaciones Pydantic (`token_pasarela`, PAN en `ultimos_4`, campos prohibidos `cbu`/`cvu`/`dni`), `X-Webhook-Secret` inválido y JWT inválido con `AUTH_DISABLED=False`. |
| `test_medios_pago_v1_nunca_expone_token_pasarela_en_respuestas_ni_logs` | `/api/v1/medios-pago` + logs JSON | Flujo completo `POST`/`GET`/`PATCH`/`DELETE` verificando ausencia total de `token_pasarela` en respuestas HTTP y en logs emitidos. |
| `test_metricas_prometheus_nunca_filtran_datos_sensibles` | Métricas OTel / Prometheus | Inspección de todos los `data_points` tras tráfico normal y tráfico hostil (PAN y JWT enviados en `tipo_vehiculo` y errores de pago), asegurando ausencia de claves prohibidas, secretos y PII. |

### 4.2. Ejecución de Pruebas y Controles

Comandos ejecutados y validados el **2026-12-01** sobre la imagen del servicio (`Python 3.11.18`, `pytest 9.2.0`):

```bash
# 1. Suite específica de privacidad y auditoría
python -m pytest -v tests/test_privacidad_auditoria.py
# Resultado: 6 passed in 0.15s

# 2. Suite completa de pruebas unitarias e integración en memoria
python -m pytest -v
# Resultado: 107 passed, 2 skipped (tests E2E de contenedores) in 1.79s

# 3. Compilación estática y verificación de contrato OpenAPI
python -m compileall -q backend
python scripts/exportar_openapi.py --check
# Resultado: OK: docs/openapi.yml está sincronizado con la aplicación FastAPI.
```

### 4.3. Controles Continuos en CI/CD

El repositorio complementa estas verificaciones en cada Pull Request mediante:
* [`.github/workflows/ci-m7.yml`](../.github/workflows/ci-m7.yml): ejecución automática de `pytest` (incluyendo `tests/test_privacidad_auditoria.py`), validación OpenAPI y análisis SAST con **Bandit** (`bandit -r backend -ll --skip B104`).
* [`.github/workflows/codeql.yml`](../.github/workflows/codeql.yml): análisis estático de seguridad **CodeQL** sobre el código Python y flujos de GitHub Actions.
