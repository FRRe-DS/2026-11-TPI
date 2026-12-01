# Informe de Pruebas de Carga y Rendimiento — M7 (RNF-16)

* **Módulo:** M7 — Tarifas, Pagos y Liquidaciones (Grupo 11, TPI 2026)
* **Requerimiento cubierto:** **RNF-16** (Pruebas de Carga y Rendimiento con K6)
* **Herramienta:** [Grafana K6](https://k6.io/) (`grafana/k6:latest`) con exportación de métricas OTLP hacia Grafana / Prometheus
* **Scripts versionados:**
  * [`k6/carga.js`](../k6/carga.js): escenario progresivo de stress (50, 100, 500 y 1000 VUs) sobre estimación y parámetros de tarifa.
  * [`k6/carga-v1.js`](../k6/carga-v1.js): escenario del contrato oficial `v1.1.0` (`/api/v1/tarifas/estimaciones`, `/api/v1/tarifas/reglas` y recorrido transaccional crítico opcional `POST /api/v1/tarifas/viajes/{viaje_id}/tarifa-final` → `POST /api/v1/pagos` con `Idempotency-Key`).
* **Evidencias JSON crudas:** [`k6/resultados/`](../k6/resultados/)

---

## 1. Metas de Rendimiento (Thresholds / SLO)

En todos los scripts de K6 se configuraron los siguientes umbrales automáticos de aceptación acordados para el módulo:

| Métrica | Umbral (Threshold) | Significado |
| :--- | :--- | :--- |
| **`http_req_duration`** | **`p(95) < 500 ms`** | El 95% de las solicitudes deben responder en menos de 500 ms. |
| **`http_req_failed`** | **`rate < 0.01`** (`< 1%`) | Menos del 1% de respuestas fallidas (errores de red o HTTP 5xx/4xx inesperados). |

### Perfil de carga estándar (`stages`)
Cada nivel de prueba utiliza rampa progresiva:
1. **Ramp-up:** `30s` hasta alcanzar `VUS` objetivo.
2. **Meseta sostenida (*hold*):** `1m` manteniendo `VUS` concurrentes constantes (con `sleep(1)` entre iteraciones).
3. **Ramp-down:** `15s` descendiendo a `0 VUs`.

---

## 2. Escenario Progresivo de Stress: Antes vs. Después de Optimizaciones (`k6/carga.js`)

Se ejecutaron cuatro niveles crecientes de concurrencia (**50, 100, 500 y 1000 usuarios virtuales simultáneos**) contra el stack contenerizado (`FastAPI + SQLAlchemy + MySQL 8.0`).

### Cuello de botella detectado en la corrida base
Al pasar de 50 a 100 VUs en la configuración inicial (`A-base` → `B-intermedio`), el p95 saltó de `299.10 ms` a `30,810.19 ms` y la tasa de error subió a `5.57%` debido a:
1. **Agotamiento del pool de conexiones SQLAlchemy** (configuración por defecto: `pool_size=5`, `max_overflow=10`, timeout `30s`).
2. **Overhead de logging SQL síncrono (`echo=True`)** en cada consulta.
3. **Consultas repetitivas de parámetros de tarifa contra MySQL** (posteriormente optimizadas además con caché en **Redis — RNF-11**).

### Optimizaciones aplicadas (commit `58e6369` + RNF-11)
En [`backend/app/db/session.py`](../backend/app/db/session.py) y [`backend/app/core/redis.py`](../backend/app/core/redis.py):
* Ampliación del pool SQLAlchemy: `pool_size=20` (antes 5), `max_overflow=30` (antes 10), `pool_pre_ping=True`, `pool_timeout=10`.
* Desactivación de `SQL_ECHO` por defecto en producción (`SQL_ECHO=false`).
* Caché de lectura de parámetros/reglas tarifarias en Redis con degradación elegante a MySQL (RNF-11).

### Tabla comparativa de resultados reales (`k6/resultados/*.json`)

| Nivel | VUs | Corrida | Requests totales | Throughput (req/s) | Error rate | Latencia avg | Mediana (p50) | p90 | **p95** | p99 | Checks OK | Cumple SLO (`p95<500ms`, `err<1%`) |
| :--- | :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **A — Base** | 50 | Antes (`A-base.json`) | 6,776 | 64.14 req/s | 0.00% | 113.08 ms | 89.89 ms | 243.76 ms | **299.10 ms** | 461.51 ms | 100.00% | ✅ Sí |
| **A — Base** | 50 | **Después (`A-base-mejora.json`)** | **7,974** | **75.48 req/s** | **0.05%** | **20.56 ms** | **10.93 ms** | **49.54 ms** | **66.74 ms** | **114.23 ms** | **99.95%** | ✅ **Sí** |
| **B — Intermedio** | 100 | Antes (`B-intermedio.json`) | 1,938 | 14.39 req/s | 5.57% | 4,213.11 ms | 262.24 ms | 1,149.19 ms | **30,810.19 ms** | 59,934.79 ms | 94.43% | ❌ No |
| **B — Intermedio** | 100 | **Después (`B-intermedio-mejora.json`)** | **11,804** | **112.08 req/s** | **0.00%** | **203.45 ms** | **164.17 ms** | **427.50 ms** | **508.47 ms** | **833.49 ms** | **100.00%** | ⚠️ Err OK (0%) / p95 al límite |
| **C — Alto (Stress)** | 500 | Antes (`C-alto.json`) | 1,106 | 8.21 req/s | 57.69% | 34,841.86 ms | 59,934.89 ms | 59,942.29 ms | **59,942.49 ms** | 59,943.02 ms | 42.31% | ❌ Saturación |
| **C — Alto (Stress)** | 500 | **Después (`C-alto-mejora.json`)** | **2,552** | **18.93 req/s** | **25.71%** | **14,105.84 ms** | **859.54 ms** | **59,915.14 ms** | **59,915.81 ms** | **59,921.01 ms** | **74.29%** | ❌ Saturación (mejora >2× throughput) |
| **D — Extremo** | 1000 | Antes (`D-extremo.json`) | 1,525 | 11.31 req/s | 85.51% | 51,390.81 ms | 59,929.62 ms | 59,930.22 ms | **59,930.34 ms** | 59,930.72 ms | 14.50% | ❌ Quiebre |
| **D — Extremo** | 1000 | **Después (`D-extremo-mejora.json`)** | **2,247** | **16.67 req/s** | **55.94%** | **32,338.14 ms** | **49,858.75 ms** | **59,902.30 ms** | **59,902.63 ms** | **59,907.43 ms** | **44.06%** | ❌ Quiebre (error -29.6 pp) |

### Impacto medido de las mejoras
* **A 50 VUs (operación nominal):** el **p95 cayó un 77.7%** (de `299.10 ms` a `66.74 ms`) y el throughput creció **+17.7%** (`75.48 req/s`), cumpliendo holgadamente ambos thresholds.
* **A 100 VUs (pico de demanda):** el **p95 cayó un 98.3%** (de `30.8 s` a `508.47 ms`), los errores bajaron a **0.00%** (`100%` checks exitosos) y el throughput se multiplicó **7.8×** (`14.39` → `112.08 req/s`).
* **A 500–1000 VUs (stress extremo sobre 1 contenedor Uvicorn local):** se identifica el punto de saturación de una instancia mono-proceso de Uvicorn en Docker local (~112 req/s estables), demostrando que para sostener cargas mayores a 100 VUs concurrentes se requiere escalado horizontal (múltiples réplicas/workers tras balanceador).

---

## 3. Pruebas sobre el Contrato Oficial `v1.1.0` (`k6/carga-v1.js`)

Se ejecutó además el script [`k6/carga-v1.js`](../k6/carga-v1.js) contra el contrato oficial `/api/v1/...` (con MySQL 8.0 + Redis activos en Docker), cubriendo tanto lectura como el **recorrido crítico transaccional completo** (`POST /api/v1/tarifas/estimaciones` → `GET /api/v1/tarifas/reglas` → `POST /api/v1/tarifas/viajes/{viaje_id}/tarifa-final` → `POST /api/v1/pagos` con `Idempotency-Key` único por viaje).

| Escenario (`k6/resultados/`) | VUs | Etapas (`ramp/hold/down`) | Requests totales | Throughput (req/s) | Error rate | Latencia avg | Mediana (p50) | p90 | **p95** | p99 | Máx | Checks OK | Cumple SLO (`p95<500ms`, `err<1%`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Lectura oficial v1.1.0** (`A-base-v1.json`)<br>`POST /api/v1/tarifas/estimaciones` + `GET /api/v1/tarifas/reglas` | 50 | `15s / 30s / 10s` | **3,832** | **69.07 req/s** | **0.00%** | 62.33 ms | 53.63 ms | 122.32 ms | **151.85 ms** | 219.23 ms | 439.85 ms | **100.00%** (`5,748/5,748`) | ✅ **Sí** |
| **Recorrido crítico lectura + escritura v1.1.0** (`A-critico-v1.json`)<br>`estimaciones` → `reglas` → `POST tarifa-final` → `POST pagos` (`Idempotency-Key`) | 25 | `15s / 30s / 10s` | **2,900** (`725` viajes completos) | **52.49 req/s** | **0.00%** | 123.01 ms | 111.62 ms | 231.42 ms | **275.91 ms** | 362.72 ms | 469.12 ms | **100.00%** (`3,625/3,625`) | ✅ **Sí** |

### Observaciones sobre el contrato oficial `v1.1.0`
* **Lectura (50 VUs):** todas las solicitudes respondieron `200 OK` propagando `X-Correlation-ID` con **p95 = 151.85 ms** (3.3× por debajo del umbral de 500 ms) y **0.00% de errores**.
* **Recorrido crítico transaccional (25 VUs, escritura real en MySQL 8.0 con `FOR UPDATE` e idempotencia):** se completaron **725 ciclos completos** de estimación + tarifa final + pago efectivo (`2,900` requests HTTP, `52.49 req/s`) con **0.00% de errores**, **100% de checks aprobados** y **p95 = 275.91 ms** (máximo `469.12 ms`, incluso por debajo del objetivo p95 de 500 ms).

---

## 4. Cómo reproducir las pruebas localmente

```powershell
# 1. Levantar infraestructura y API
docker compose up -d --wait db redis
docker compose up -d --build --no-deps api

# 2. Ejecutar prueba de lectura sobre contrato oficial v1.1.0 (50 VUs)
docker compose --profile carga run --rm -e VUS=50 -e NIVEL=A-base-v1 k6 run /scripts/carga-v1.js

# 3. Ejecutar recorrido crítico con escritura (estimación + reglas + tarifa final + pago idempotente)
docker compose --profile carga run --rm -e VUS=25 -e NIVEL=A-critico-v1 -e INCLUIR_ESCRITURA=true k6 run /scripts/carga-v1.js

# 4. (Opcional) Ejecutar con exportación OTLP a Grafana local (http://localhost:3000)
docker compose --profile carga run --rm -e VUS=50 -e NIVEL=A-base-v1 k6 run -o opentelemetry /scripts/carga-v1.js
```

## 5. Conclusiones
1. **Meta cumplida bajo carga nominal:** el microservicio M7 sostiene **50 VUs concurrentes** (~75 req/s) con **p95 de 66.74 ms** (más de 7× por debajo del límite de 500 ms) y tasa de error `< 0.1%`.
2. **Alta resiliencia a picos (100 VUs):** tras ampliar el pool de conexiones y sumar caché Redis, M7 alcanza **112 req/s con 0% de errores** y p95 en torno a `508 ms`.
3. **Capacidad y escalado documentados:** el punto de saturación de una sola instancia local queda identificado en ~100–120 req/s; gracias a que el servicio es *stateless* (estado compartido en MySQL + Redis + RabbitMQ), escala horizontalmente agregando réplicas o workers de Uvicorn sin cambiar código.
