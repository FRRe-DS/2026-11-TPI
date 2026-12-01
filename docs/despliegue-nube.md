# Despliegue en la Nube — M7 (Tarifas, Pagos y Liquidaciones)

Este documento detalla el despliegue del microservicio **M7** en un entorno cloud cumpliendo con el **RNF-18 (Portabilidad)**: el mismo código y contenedor Docker funcionan tanto en desarrollo local como en la nube sin modificar código fuente, configurando todo mediante variables de entorno.

---

## 1. Proveedores utilizados

| Componente | Proveedor | Plan / Detalle |
| :--- | :--- | :--- |
| **API Backend (FastAPI)** | **Render** | Web Service con runtime **Docker** (plan Free). Puerto dinámico mediante `${PORT:-8000}`. |
| **Base de datos MySQL 8** | **Aiven** | Servicio gestionado **MySQL 8** (plan Developer con créditos gratuitos de prueba, conexión SSL). |

---

## 2. Requisitos previos en el repositorio

El repositorio ya contempla los ajustes de portabilidad necesarios para cualquier proveedor PaaS/Cloud:

* **`backend/Dockerfile`**: arranca Uvicorn usando expansión de puerto dinámico (`--port ${PORT:-8000}`).
* **`backend/app/core/config.py` y `backend/app/main.py`**: leen `CORS_ORIGINS` desde variables de entorno (lista separada por comas o `*` por defecto).
* **Degradación elegante**: si Redis o RabbitMQ no están disponibles en la nube (`REDIS_ENABLED=false`, `RABBITMQ_ENABLED=false`), M7 opera directamente sobre MySQL sin fallar.

---

## 3. Paso a paso para desplegar desde cero

### A. Base de datos MySQL gestionada (Aiven)
1. Ingresar a [console.aiven.io](https://console.aiven.io/) y crear un nuevo servicio **MySQL**.
2. Esperar a que el estado del servicio pase a **Running**.
3. En la pestaña **Overview → Connection information**, copiar `Host`, `Port`, `User`, `Password` y `Database name` (`defaultdb`).
4. Conectarse a la base de datos (con DBeaver, MySQL Workbench o cliente Python/CLI con SSL) y ejecutar el script **`init-db/01-init.sql`** para crear las tablas y semillas iniciales de M7.

### B. Backend en la nube (Render)
1. Ingresar a [dashboard.render.com](https://dashboard.render.com/) y seleccionar **New + → Web Service**.
2. Conectar el repositorio **`https://github.com/FRRe-DS/2026-11-TPI`** (vía GitHub o *Public Git Repository*).
3. Configurar los parámetros del servicio:
   * **Name:** `m7-tarifas-pagos`
   * **Branch:** `develop` (o `feat/despliegue-nube-rnf18` durante el desarrollo)
   * **Language / Runtime:** `Docker`
   * **Root Directory:** *(vacío — Build Context en la raíz `.`)*
   * **Dockerfile Path:** `backend/Dockerfile`
   * **Instance Type:** `Free`
4. Cargar las variables de entorno indicadas en la siguiente sección dentro de **Environment Variables**.
5. Hacer clic en **Deploy Web Service** y esperar a que el estado pase a **Live**.

---

## 4. Variables de entorno requeridas

> **Nota de seguridad:** No incluir contraseñas, tokens ni secretos reales en el repositorio ni en la documentación. Completar los valores marcados entre `< >` directamente en el panel del proveedor cloud.

| Variable | Requerida | Valor de ejemplo / Formato | Descripción |
| :--- | :---: | :--- | :--- |
| `DATABASE_URL` | Sí | `mysql+pymysql://<usuario>:<password>@<host>:<puerto>/<nombre_bd>` | Cadena de conexión a MySQL 8 gestionado (Aiven). |
| `CORS_ORIGINS` | Sí | `*` (o `https://mi-frontend.app`) | Orígenes permitidos para CORS, separados por coma. |
| `AUTH_DISABLED` | Sí | `true` (o `false` con Keycloak público) | Desactiva validación JWT cuando no hay Keycloak desplegado. |
| `KEYCLOAK_ISSUER_URI` | Condicional | `https://<keycloak-host>/realms/ds-2026-realm` | Requerida solo si `AUTH_DISABLED=false`. |
| `REDIS_ENABLED` | Sí | `false` | Habilita o desactiva el caché Redis (M7 degrada a MySQL si es `false`). |
| `RABBITMQ_ENABLED` | Sí | `false` | Habilita o desactiva la mensajería RabbitMQ. |
| `PASARELA_PAGO_URL` | No | *(vacío)* | URL de pasarela externa; vacío activa el modo simulado. |
| `WEBHOOK_PASARELA_SECRET` | Sí | `<secreto_seguro>` | Clave secreta para validar firmas de webhooks de pago. |
| `PORT` | Automática | `10000` (asignada por Render) | Puerto inyectado por el proveedor cloud; por defecto `8000` en local. |

---

## 5. Evidencias de funcionamiento

### URLs públicas desplegadas
* **Servicio base:** `https://m7-tarifas-pagos.onrender.com`
* **Healthcheck:** `https://m7-tarifas-pagos.onrender.com/health`
* **Documentación Swagger (OpenAPI 3.0):** `https://m7-tarifas-pagos.onrender.com/docs`

### Respuesta verificada de `GET /health`
Estado HTTP `200 OK`, confirmando conectividad activa entre Render y MySQL en Aiven:

```json
{"status":"ok","service":"M7 - Tarifas, Pagos y Liquidaciones"}
```

### Capturas de evidencia

**Respuesta de `GET /health`:**
![Evidencia /health](img/health.png)

**Documentación Swagger en `GET /docs`:**
![Evidencia /docs](img/docs.png)