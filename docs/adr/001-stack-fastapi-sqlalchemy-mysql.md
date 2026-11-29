# ADR-001: Stack FastAPI, SQLAlchemy 2 ORM y MySQL 8 Aislado

* **Estado**: Aceptado
* **Fecha**: 2026-11-29

## Contexto

El Módulo 7 (Tarifas, Pagos y Liquidaciones) debe exponer una API REST tipada y documentada bajo OpenAPI 3.1, operar de forma desacoplada respecto al resto de los microservicios del consorcio (M4, M5, M6, M8, M9) y mantener su propia persistencia relacional con integridad transaccional para operaciones financieras.

## Decisión

1. **Framework Web**: Se adopta **FastAPI** sobre Python 3.11 + Uvicorn, aprovechando validación automática con **Pydantic v2** y generación nativa del esquema OpenAPI.
2. **Persistencia ORM**: Se adopta **SQLAlchemy 2.x** con el driver **PyMySQL** (`mysql+pymysql://`), encapsulando el ciclo de vida de la sesión por petición mediante `get_db()` en `app/db/session.py` con `pool_pre_ping=True`.
3. **Base de datos aislada**: Cada microservicio posee su propia base de datos (*Database per Service*). M7 utiliza una instancia dedicada de **MySQL 8.0** (`mysql_m7_pagos`, esquema `m7`), inicializada vía `init-db/01-init.sql`.
4. **Arquitectura en capas**: Separación explícita entre `api/v1/endpoints` (transporte HTTP), `schemas` (contratos Pydantic), `services` (reglas de negocio) y `models` (entidades ORM).

## Consecuencias

* **Positivas**:
  * Aislamiento total de datos financieros respecto a otros módulos.
  * Tipado fuerte de entrada/salida y compatibilidad directa con el contrato común (`docs/openapi.yml`).
  * Facilidad para ejecutar pruebas unitarias e integración en memoria (SQLite/`TestClient`).
* **Negativas / Pendientes**:
  * Al no compartir base de datos con M6 (Viajes), M7 confía en los identificadores externos (`viaje_id`, `cliente_id`, `conductor_id`) y requerirá mensajería asíncrona (RabbitMQ en TP2) para sincronización eventual de eventos.
