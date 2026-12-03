# 🚕 Módulo 7: Tarifas, Pagos y Liquidaciones

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-005571?style=for-the-badge&logo=fastapi)
![Docker](https://img.shields.io/badge/Docker-2496ED?style=for-the-badge&logo=docker&logoColor=white)
![Keycloak](https://img.shields.io/badge/Keycloak-24.0-0097CE?style=for-the-badge&logo=Keycloak&logoColor=white)
![MySQL](https://img.shields.io/badge/MySQL-8.0-4479A1?style=for-the-badge&logo=mysql&logoColor=white)

Bienvenido al repositorio del **Grupo 11**. Somos los encargados de desarrollar el Módulo 7 para el Sistema Integrado de Viajes y Transporte (TPI 2026).

---

## 📖 ¿Qué hacemos en este módulo?

Nuestro microservicio es el corazón financiero de la plataforma:

*   **🪙 Tarifas:** Calculamos el precio estimado y final de los viajes basándonos en distancia, tiempo, tipo de vehículo y parámetros de negocio configurables.
*   **💳 Pagos:** Gestionamos métodos de pago, autorizaciones, capturas, cargos de cancelación y reintegros con garantía de idempotencia.
*   **💰 Liquidaciones:** Administramos los saldos y transferencias correspondientes a los conductores tras cada ciclo de facturación.

Consulta la lista detallada en [docs/requerimientos.md](docs/requerimientos.md).

Nos integramos con los módulos de Clientes (M2), Solicitudes (M5), Viajes (M6) y Reservas (M9) a través de contratos HTTP y tokens JWT validados por Keycloak.

---

## 👥 Integrantes del Equipo

*   👤 **Godoy Marianela Yasmin**
*   👤 **Martínez Carlos Exequiel**
*   👤 **Ocampo Santiago Mariano**
*   👤 **Pare Collante Agustina**
*   👤 **Quiroz Marina de los Milagros**
*   👤 **Sanchez Romina**
*   👤 **Salas Juliana**
*   👤 **Sarachaga Lautaro Leonel**
*   👤 **Toledo Francisco Santiago** 

---

## ⚙️ DevOps

El trabajo de DevOps sobre este módulo está documentado en la siguiente bitácora:

📒 **[Bitácora TPI DevOps](https://docs.google.com/document/d/14XJ-0KGC0pLvHALp6r6SGuVEUnhSInEj8MNiF35w47o/edit?usp=sharing)**

---

## 🛠️ Guía de Inicio Rápido

### 1. Variables de Entorno
Copia la plantilla y configura tus credenciales locales:
```bash
cp .env.example .env
```

### 2. Levantar la Infraestructura Base (Keycloak + MySQL)
```bash
docker compose up -d
```
> **Nota:** Keycloak se inicializará automáticamente con el Realm del proyecto en el puerto `8080`, y MySQL se levantará en el puerto `3306` ejecutando los scripts de inicialización de `init-db/`.

Si ya tenías un volumen MySQL creado y la API devuelve un error `LookupError: 'AUTO' is not among the defined enum values` al estimar tarifas, ejecutá una vez esta migración desde PowerShell:
```powershell
Get-Content .\init-db\02-normalizar-reglas-tarifa-enum.sql | docker exec -i mysql_m7_pagos sh -c 'mysql -u"$MYSQL_USER" -p"$MYSQL_PASSWORD" "$MYSQL_DATABASE"'
```

### 3. Entorno Virtual de Python y Dependencias

**En Windows (PowerShell):**
```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

**En macOS / Linux (Bash / Zsh):**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 4. Ejecutar la API en Desarrollo

Desde la raíz del proyecto:
```bash
uvicorn backend.app.main:app --reload --port 8000
```
O ingresando al directorio `backend/`:
```bash
cd backend
uvicorn main:app --reload --port 8000
```

La documentación interactiva estará disponible en:
- Swagger UI: [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)
- Redoc: [http://127.0.0.1:8000/redoc](http://127.0.0.1:8000/redoc)

### 5. Ejecutar Pruebas Automatizadas

**Pruebas unitarias y de integración rápida (en memoria):**
```bash
pytest --ignore=tests/e2e
```

**Pruebas End-to-End Distribuidas del Consorcio (RNF-07):**
Levanta MySQL 8.0, Redis, RabbitMQ, Keycloak (`AUTH_DISABLED=false`), el worker `m7_consumer` y los contenedores pares del consorcio (`M4`, `M6`, `M8`, `M9`):
```bash
docker compose --profile consorcio -f docker-compose.yaml -f docker-compose.e2e.yml up -d --build --wait
E2E_BASE_URL=http://localhost:8000 \
E2E_KEYCLOAK_URL=http://localhost:8080 \
E2E_M4_URL=http://localhost:8004 \
E2E_M6_URL=http://localhost:8006 \
E2E_M8_URL=http://localhost:8008 \
E2E_M9_URL=http://localhost:8009 \
E2E_REDIS_HOST=localhost \
WEBHOOK_PASARELA_SECRET=e2e-webhook-secret \
pytest -v tests/e2e
```

### 6. Ejecutar el cliente web responsive (RNF-15)

Con la API M7 activa en `http://127.0.0.1:8000`, abrí otra terminal:

```powershell
cd frontend
npm install
Copy-Item .env.example .env
npm run dev
```

Abrí [http://127.0.0.1:3000](http://127.0.0.1:3000). La URL de la API se configura con `VITE_API_URL` en `frontend/.env`. El cliente incluye pantallas para estimar tarifas, administrar medios de pago, consultar pagos y revisar saldo/liquidaciones. Para compilar, lint y pruebas: `npm run build`, `npm run lint` y `npm test`.

---

## 📄 Especificación OpenAPI Formal (RNF-03)

El contrato OpenAPI 3.0.3 de M7 se encuentra versionado en [docs/openapi.yml](docs/openapi.yml), incluyendo:
*   Schemas tipados de solicitud y respuesta para Tarifas, Pagos y Liquidaciones.
*   Esquema de errores estándar **RFC 9457** (`application/problem+json` con `Problema`) y correlación mediante `X-Request-Id`.
*   Declaración de seguridad JWT (Keycloak `ds-2026-realm`) y scopes por endpoint.

### Regenerar y validar el contrato localmente
Cada vez que modifiques endpoints o schemas en FastAPI, regenerá el archivo estático y validalo con la misma herramienta del repositorio central (`FRRe-DS/2026-TPI`):

```bash
python scripts/exportar_openapi.py
python scripts/exportar_openapi.py --check
npx --yes @apidevtools/swagger-cli validate docs/openapi.yml
```

---

---

## 📨 Catálogo de Eventos Común y Consumidor M6 (RNF-03.1 / RNF-10)

El contrato de comunicación asíncrona de M7 se encuentra documentado en [docs/catalogo-eventos.md](docs/catalogo-eventos.md), detallando:
*   Formato estándar de mensajes (*Envelope* JSON en `snake_case` con `event_id`, `correlation_id` e `idempotency_key`).
*   Eventos emitidos por M7 hacia otros módulos (`pago.autorizado`, `pago.capturado`, `pago.fallido`, `cargo_cancelacion.registrado`, `pago.reintegrado` y `liquidacion.generada`).
*   Consumidor adaptable para eventos de M6/M9 en `backend/app/core/rabbitmq_consumer.py` (servicio `consumidor_m6` en `docker-compose.yaml` o `python -m app.core.rabbitmq_consumer`), que declara la cola duradera `m7.trips` enlazada a `m6.events` (`RABBITMQ_M6_EXCHANGE`, `RABBITMQ_M6_ROUTING_KEYS`), soporta el formato real de M6 (`tripId` en raíz, `TripCreated`, `TripCompleted` con `closure.durationSeconds / 60` y `TripCancelled` con regla RF-7.4 en M7) y deduplica por `eventId` (RNF-09).

## 🧪 Pruebas E2E y Carga del Contrato Oficial (`/api/v1/...`)

*   **E2E contra MySQL real en Docker:** `tests/e2e/test_flujo_v1_e2e.py` (recorre estimación, tarifa final, pago + idempotencia + webhook `X-Webhook-Secret`, reembolso, cargo por cancelación, liquidación, transferencia y saldo).
*   **Prueba de carga K6 para contrato oficial (RNF-16):** ver metodología, umbrales y resultados en [docs/pruebas-carga-k6.md](docs/pruebas-carga-k6.md).
    ```bash
    # Escenario lectura (/api/v1/tarifas/estimaciones + /api/v1/tarifas/reglas)
    docker compose --profile carga run --rm -e VUS=50 -e NIVEL=A-base-v1 k6 run /scripts/carga-v1.js

    # Recorrido crítico lectura + escritura (estimación + reglas + tarifa final + pago idempotente)
    docker compose --profile carga run --rm -e VUS=25 -e NIVEL=A-critico-v1 -e INCLUIR_ESCRITURA=true k6 run /scripts/carga-v1.js
    ```

## 🛡️ Resiliencia Activa (RNF-13)

Las llamadas a dependencias externas (como la pasarela de pagos en `backend/app/clients/pasarela.py`) utilizan `backend/app/core/resiliencia.py` con:
*   **Timeouts configurables** (`HTTP_TIMEOUT_SEGUNDOS`, por defecto `2.0` s) sin bloqueos indefinidos.
*   **Reintentos limitados con backoff exponencial** (`HTTP_MAX_REINTENTOS=3`, `HTTP_BACKOFF_BASE_SEGUNDOS=0.2`) únicamente ante errores transitorios (`Timeout`, errores de red, HTTP `429`/`5xx`), propagando `Idempotency-Key`.
*   **Circuit Breaker** (`CIRCUIT_BREAKER_FALLOS_MAX=5`, `CIRCUIT_BREAKER_RESET_SEGUNDOS=30.0`) con estados `CLOSED -> OPEN -> HALF_OPEN -> CLOSED`.
*   **Respuesta explícita ante indisponibilidad:** HTTP `503` en formato RFC 9457 (`application/problem+json`) con encabezado `Retry-After` y rollback transaccional limpio.
*   Si `PASARELA_PAGO_URL` se deja vacía, M7 opera en modo simulado local.
*   **Mercado Pago (Sandbox):** adaptador opcional sobre `/v1/payments` con el mismo cliente resiliente y webhook firmado `POST /api/v1/pagos/webhooks/mercadopago` (fuera del contrato oficial). Configuración, tarjetas de prueba y webhook en [docs/integracion-mercadopago.md](docs/integracion-mercadopago.md).

---

## 🔎 Trazabilidad y Correlación (RNF-14)

El microservicio emite **logs estructurados en JSON** (listos para Loki/Grafana) configurados en `backend/app/core/trazabilidad.py`:
*   Cada solicitud acepta y devuelve los encabezados `X-Correlation-ID` y `X-Request-Id` (si faltan o son inválidos se generan automáticamente) y soporta correlación por `viaje_id` y `reserva_id` (`X-Viaje-Id`, `X-Reserva-Id` o contexto de operación).
*   Los atributos `correlation.id`, `request.id`, `viaje.id` y `reserva.id` se inyectan en el span activo de **OpenTelemetry**, y cada log JSON incluye `trace_id` y `span_id` para navegar directo entre logs (Loki) y trazas (Tempo).
*   Las llamadas salientes del cliente HTTP resiliente (`backend/app/core/resiliencia.py`) propagan automáticamente los headers de correlación.

---

## 🔒 Contratos de Seguridad (Scopes)
Los endpoints protegidos requieren tokens JWT emitidos por Keycloak con los siguientes permisos según el dominio:
*   `tarifas:read` / `tarifas:write`
*   `pagos:read` / `pagos:write`
*   `liquidaciones:read` / `liquidaciones:write`