# Arquitectura del Microservicio M7 — Tarifas, Pagos y Liquidaciones

Este documento describe la arquitectura actual del Módulo 7 (**M7**) en la rama `feat/arquitectura-rnf20` (sincronizada con `develop`) siguiendo el modelo **C4** (niveles de Contenedor y Componente), los **diagramas de secuencia** de los flujos críticos de cobro y liquidación, y los **ADRs** (*Architecture Decision Records*) en [`docs/adr/`](./adr/).

---

## 1. Modelo C4 — Nivel 2: Diagrama de Contenedores

Muestra los contenedores desplegados mediante `docker-compose.yaml` y su interacción con los actores y módulos del consorcio.

```mermaid
flowchart TB
    subgraph Externos["Actores y Módulos del Consorcio"]
        Clientes["Clientes / Conductores / Operadores"]
        Modulos["Módulos Externos (M5, M6 Viajes, M9 Reservas)"]
    end

    subgraph M1["Módulo 1 — Identidad"]
        Keycloak["m1_keycloak\n(Keycloak 24.0.0 · Puerto 8080)\nRealm: ds-2026-realm"]
    end

    subgraph M7["Límite del Sistema M7 — Tarifas, Pagos y Liquidaciones"]
        API["m7_fastapi\n(Python 3.11 · FastAPI / Uvicorn · Puerto 8000)\nAPI REST, lógica de negocio y telemetría"]
        DB[("mysql_m7_pagos\n(MySQL 8.0 · Puerto 3306)\nEsquema aislado 'm7'")]
        Redis[("m7_redis\n(Redis 7 Alpine · Puerto 6379)\nCaché de tarifas y short-circuit de idempotencia (RNF-11)")]
        MQ["m7_rabbitmq\n(RabbitMQ 3 Alpine · Puertos 5672 / 15672)\nBroker AMQP · Exchange: transporte.eventos (RNF-10)"]
        Obs["m7_observabilidad\n(grafana/otel-lgtm · Puertos 3000 / 4317 / 4318)\nOTel Collector · Tempo · Prometheus · Loki · Grafana"]
    end

    Clientes -->|"HTTPS / JSON (Swagger o UI)"| API
    Modulos -->|"HTTP / JSON + X-Request-Id"| API
    Clientes -.->|"OAuth2 / OIDC (Authorization Code)"| Keycloak
    Modulos -.->|"OAuth2 (Client Credentials)"| Keycloak
    API -.->|"Validación JWT / JWKS y Scopes OAuth2 (RNF-12)"| Keycloak
    API -->|"SQLAlchemy 2 + PyMySQL (TCP 3306)"| DB
    API -->|"redis-py (TCP 6379)"| Redis
    API -->|"pika AMQP (TCP 5672)"| MQ
    MQ -.->|"Eventos asíncronos (pago.capturado -> M8 Comprobantes PDF)"| Modulos
    API -->|"OTLP gRPC / HTTP (Trazas, Métricas, Logs)"| Obs
```

---

## 2. Modelo C4 — Nivel 3: Diagrama de Componentes (`m7_fastapi`)

Muestra la organización interna en capas del paquete `backend/app/` sobre la rama actual.

```mermaid
flowchart TB
    Req(["Solicitud HTTP entrante"]) --> Main["main.py\n(FastAPI App, CORS, Middleware log_requests con X-Request-Id, /health)"]

    subgraph Core["app/core/ — Infraestructura Transversal"]
        Config["config.py\n(Settings desde .env)"]
        Errors["errors.py\n(RFC 9457 application/problem+json)"]
        Metricas["metricas.py\n(Contadores e histogramas OTel)"]
        RedisCore["redis.py\n(Caché seguro y fallback RNF-11)"]
        MQCore["rabbitmq.py\n(Publicador resiliente RNF-10)"]
        Security["security.py\n(Validación JWT Keycloak y Scopes RNF-12)"]
        OpenAPI["openapi.py\n(Metadatos y esquema OpenAPI)"]
    end

    subgraph API["app/api/v1/ — Capa de Presentación"]
        Router["router.py"]
        EpTarifas["endpoints/tarifas.py"]
        EpPagos["endpoints/pagos.py"]
        EpLiq["endpoints/liquidaciones.py"]
    end

    subgraph Schemas["app/schemas/ — Contratos Pydantic"]
        SchAll["tarifas · medios_pago · pagos · liquidaciones · health"]
    end

    subgraph Services["app/services/ — Lógica de Negocio"]
        SrvTarifas["tarifas.py\n(@medir_estimacion)"]
        SrvMedios["medios_pago.py"]
        SrvPagos["pagos.py\n(@medir_operacion_pago · FOR UPDATE)"]
        SrvLiq["liquidaciones.py\n(Idempotencia y concurrencia)"]
    end

    subgraph Data["app/db/ y app/models/ — Persistencia ORM"]
        Session["db/session.py\n(Engine SQLAlchemy + get_db)"]
        Models["models/\n(ParametroTarifa, MedioPago, Pago,\nOperacionFinanciera, Liquidacion)"]
    end

    Main --> Router
    Main --> Errors
    Main --> Config
    Main --> OpenAPI

    Router --> EpTarifas
    Router --> EpPagos
    Router --> EpLiq

    EpTarifas --> Schemas
    EpPagos --> Schemas
    EpLiq --> Schemas

    EpTarifas --> SrvTarifas
    EpPagos --> SrvMedios
    EpPagos --> SrvPagos
    EpLiq --> SrvLiq

    SrvTarifas --> Metricas
    SrvPagos --> Metricas

    SrvTarifas --> Models
    SrvMedios --> Models
    SrvPagos --> Models
    SrvLiq --> Models
    Models --> Session
    Session --> DB[("MySQL 8.0 (m7)")]
```

---

## 3. Diagramas de Secuencia

### 3.1. Flujo de Cobro (Autorización y Captura con Control de Concurrencia RNF-08)

Refleja la implementación actual en `app/api/v1/endpoints/pagos.py` y `app/services/pagos.py`, incluyendo idempotencia por `idempotency_key`, bloqueos pesimistas `FOR UPDATE`, recuperación ante `IntegrityError` y métricas OpenTelemetry.

```mermaid
sequenceDiagram
    autonumber
    actor Caller as M6 Viajes / Cliente
    participant MW as Middleware (main.py)
    participant EP as endpoints/pagos.py
    participant Srv as services/pagos.py
    participant Met as core/metricas.py
    participant DB as MySQL (pagos / operaciones_financieras)

    Note over Caller,DB: Fase 1 — Autorización de Pago (POST /pagos/autorizar)
    Caller->>MW: POST /pagos/autorizar (PagoAutorizarRequest, X-Request-Id)
    MW->>EP: Pasa request + request_id
    EP->>Srv: autorizar_pago(datos, db)
    Srv->>DB: SELECT OperacionFinanciera WHERE idempotency_key = ?
    alt Clave ya procesada
        DB-->>Srv: OperacionFinanciera + Pago existente
        Srv-->>EP: 200 OK ("Operación ya procesada", pago)
    else Clave nueva
        opt medio_pago_id provisto
            Srv->>DB: SELECT MedioPago WHERE id = ?
            alt Medio de pago inexistente
                DB-->>Srv: None
                Srv-->>EP: HTTPException 404 (M7_MEDIO_PAGO_NO_ENCONTRADO)
            end
        end
        Srv->>DB: INSERT Pago (estado="autorizado") + OperacionFinanciera
        Srv->>DB: COMMIT
        alt IntegrityError por race condition (misma clave o viaje_id)
            DB-->>Srv: IntegrityError -> ROLLBACK
            Srv->>DB: Re-consulta OperacionFinanciera / Pago
            Srv-->>EP: 200 OK (si fue misma idempotency_key) o 409 (M7_VIAJE_YA_TIENE_PAGO)
        else Commit exitoso
            DB-->>Srv: Pago persistido
            Srv->>Met: Registra m7.pagos.operaciones (operacion="autorizacion", resultado="ok")
            Srv-->>EP: 200 OK ("Pago autorizado", pago)
        end
    end
    EP-->>MW: Respuesta JSON
    MW-->>Caller: Respuesta + Header X-Request-Id

    Note over Caller,DB: Fase 2 — Captura de Pago con Bloqueo Pesimista (POST /pagos/capturar · RNF-08)
    Caller->>MW: POST /pagos/capturar (PagoCapturarRequest: pago_id, monto_final, idempotency_key)
    MW->>EP: Pasa request + request_id
    EP->>Srv: capturar_pago(datos, db)
    Srv->>DB: Chequeo rápido: SELECT OperacionFinanciera WHERE idempotency_key = ?
    alt Clave ya procesada
        DB-->>Srv: OperacionFinanciera + Pago existente
        Srv-->>EP: 200 OK ("Captura ya procesada", pago)
    else Clave nueva
        Srv->>DB: SELECT Pago WHERE id = pago_id FOR UPDATE (Bloqueo pesimista)
        alt Pago no existe
            DB-->>Srv: None
            Srv-->>EP: HTTPException 404 (M7_PAGO_NO_ENCONTRADO)
        else Re-chequeo idempotencia bajo el lock
            Srv->>DB: SELECT OperacionFinanciera WHERE idempotency_key = ?
            alt Ya capturado por hilo concurrente
                Srv-->>EP: 200 OK ("Captura ya procesada", pago)
            else Estado no permite captura
                Srv-->>EP: HTTPException 409 (M7_PAGO_ESTADO_NO_PERMITE_CAPTURA)
            else Estado válido
                Srv->>DB: UPDATE Pago (monto_final, estado="capturado", capturado_en)
                Srv->>DB: INSERT OperacionFinanciera (tipo="captura", resultado="ok")
                Srv->>DB: COMMIT (libera lock)
                DB-->>Srv: Pago actualizado
                Srv->>Met: Registra m7.pagos.operaciones (operacion="captura", resultado="ok")
                Srv-->>EP: 200 OK ("Pago capturado", pago)
            end
        end
    end
    EP-->>MW: Respuesta JSON
    MW-->>Caller: Respuesta + Header X-Request-Id
```

---

### 3.2. Flujo de Liquidación de Conductores

Refleja la implementación actual en `app/api/v1/endpoints/liquidaciones.py` y `app/services/liquidaciones.py`.

```mermaid
sequenceDiagram
    autonumber
    actor Op as Operador / Sistema
    participant MW as Middleware (main.py)
    participant EP as endpoints/liquidaciones.py
    participant Srv as services/liquidaciones.py
    participant DB as MySQL (liquidaciones)

    Note over Op,DB: Creación de Liquidación (POST /liquidaciones)
    Op->>MW: POST /liquidaciones (LiquidacionRequest, X-Request-Id)
    MW->>EP: Pasa request + request_id
    EP->>Srv: crear_liquidacion(datos, db)
    Srv->>DB: SELECT Liquidacion WHERE idempotency_key = ?
    alt Liquidación ya registrada
        DB-->>Srv: Liquidacion existente
        Srv-->>EP: 200 OK ("Liquidación ya registrada", liquidacion)
    else Nueva liquidación
        Srv->>Srv: Parsea fechas desde / hasta (ISO 8601)
        Srv->>DB: INSERT Liquidacion (estado="pendiente", bruto, comision, neto, cantidad_viajes)
        Srv->>DB: COMMIT
        alt IntegrityError por concurrencia con misma idempotency_key
            DB-->>Srv: IntegrityError -> ROLLBACK
            Srv->>DB: Re-consulta Liquidacion
            Srv-->>EP: 200 OK ("Liquidación ya registrada", liquidacion)
        else Commit exitoso
            DB-->>Srv: Liquidacion persistida
            Srv-->>EP: 200 OK ("Liquidación creada", liquidacion)
        end
    end
    EP-->>MW: Respuesta JSON
    MW-->>Op: Respuesta + Header X-Request-Id

    Note over Op,DB: Consulta de Liquidaciones (GET /liquidaciones/{conductor_id})
    Op->>MW: GET /liquidaciones/{conductor_id}
    MW->>EP: Pasa request + request_id
    EP->>Srv: listar_liquidaciones_conductor(conductor_id, db)
    Srv->>DB: SELECT Liquidacion WHERE conductor_id = ? ORDER BY creado_en DESC
    DB-->>Srv: Lista de Liquidacion
    Srv-->>EP: Lista serializada
    EP-->>MW: 200 OK (JSON Array)
    MW-->>Op: Respuesta + Header X-Request-Id
```

---

## 4. Decisiones Arquitectónicas (ADRs)

| ADR | Título | Estado |
| --- | --- | --- |
| [ADR-001](./adr/001-stack-fastapi-sqlalchemy-mysql.md) | Stack FastAPI, SQLAlchemy 2 ORM y MySQL 8 aislado | Aceptado |
| [ADR-002](./adr/002-errores-rfc9457-y-correlacion.md) | Manejo de errores RFC 9457 y correlación con `X-Request-Id` | Aceptado |
| [ADR-003](./adr/003-idempotencia-operaciones-financieras.md) | Control de idempotencia y concurrencia (`FOR UPDATE`) en BD | Aceptado |
| [ADR-004](./adr/004-observabilidad-opentelemetry.md) | Observabilidad con OpenTelemetry y stack `grafana/otel-lgtm` | Aceptado |
| [ADR-005](./adr/005-cache-redis-rnf11.md) | Estrategia de Caché y Estado Efímero con Redis (RNF-11) | Aceptado |
| [ADR-006](./adr/006-mensajeria-rabbitmq-rnf10.md) | Mensajería Asíncrona con RabbitMQ y Catálogo de Eventos (RNF-10) | Aceptado |
| [ADR-007](./adr/007-seguridad-keycloak-jwt-rnf12.md) | Autenticación, Autorización y Validación de JWT con Keycloak (RNF-12) | Aceptado |
