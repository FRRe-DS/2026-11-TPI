# Integración con Mercado Pago (Sandbox)

M7 puede cobrar los pagos con tarjeta a través de la API REST de Mercado Pago (`/v1/payments`) sin cambiar el contrato oficial v1.1.0: los endpoints `/api/v1/...` y sus respuestas son los mismos. El adaptador vive en `backend/app/clients/pasarela.py` y reutiliza `ClienteHttpResiliente` (timeout, reintentos con backoff, Circuit Breaker y `503` RFC 9457 con `Retry-After`).

Sin configurar Mercado Pago, todo sigue igual: con `PASARELA_PAGO_URL` vacía M7 opera en modo simulado, y con otra URL usa la pasarela genérica (`/autorizaciones`, `/capturas`, `/reintegros`).

## 1. Cuentas de prueba

1. Entrar a <https://www.mercadopago.com.ar/developers/panel/app> y crear una aplicación (producto **Checkout Bricks / Checkout API**).
2. En **Cuentas de prueba** crear dos usuarios: un **vendedor** y un **comprador**.
3. Iniciar sesión con el usuario vendedor de prueba y copiar desde **Credenciales de prueba**:
   - `Public Key` (`TEST-...`) → frontend.
   - `Access Token` (`TEST-...`) → backend.
4. En **Webhooks** configurar la URL (sección 4), marcar el evento **Pagos** y copiar la **clave secreta**.

> Las credenciales van solo en `.env` / `frontend/.env` (ignorados por git) o en las variables del servicio en Render. Nunca en el repositorio.

## 2. Variables de entorno

Backend (`.env`):

| Variable | Ejemplo | Descripción |
|---|---|---|
| `PASARELA_PAGO_URL` | `https://api.mercadopago.com` | Base URL de la API. |
| `PASARELA_PROVEEDOR` | `auto` | `auto` activa Mercado Pago si la URL contiene `mercadopago.com` y hay token; `mercadopago` lo fuerza; `generica` lo desactiva. |
| `MP_ACCESS_TOKEN` | `TEST-...` | Access token del vendedor de prueba. Se redacta en los logs (RNF-19). |
| `MP_WEBHOOK_SECRET` | *(clave del panel)* | Si está definida, el webhook exige firma `x-signature` válida (si no, `401`). |
| `MP_NOTIFICATION_URL` | `https://m7-tarifas-pagos.onrender.com/api/v1/pagos/webhooks/mercadopago` | URL pública que se envía en cada pago. |
| `MP_CAPTURE_INMEDIATO` | `true` | `true`: cobro inmediato. `false`: pre-autorización y captura posterior. |
| `MP_DEFAULT_PAYER_EMAIL` | `comprador.prueba@m7.tpi.local` | Email del pagador. M7 no guarda emails reales (RNF-19); en Sandbox conviene el del comprador de prueba. |
| `HTTP_TIMEOUT_SEGUNDOS` | `6.0` | El Sandbox suele tardar más de 2 s; con el valor por defecto aparecen 503 por timeout. |

Frontend (`frontend/.env`):

| Variable | Descripción |
|---|---|
| `VITE_MP_PUBLIC_KEY` | Public key `TEST-...`. Si está vacía, el formulario de medios de pago es el manual de siempre y no se carga ningún script externo. |

## 3. Flujo

1. **Registrar tarjeta:** en *Medios de pago → Agregar → Tarjeta* aparece el Card Payment Brick. Mercado Pago tokeniza la tarjeta en su iframe y el frontend llama a `POST /api/v1/medios-pago` con `token_pasarela = "mp|<card_token>|<payment_method_id>[|<issuer_id>]"`. El token nunca se devuelve en las respuestas.
2. **Pagar:** `POST /api/v1/pagos` genera el `pago_id`, busca el token del medio vigente (predeterminado primero) y llama a `POST /v1/payments` con `external_reference = pago_id` y `X-Idempotency-Key`.
   - `approved` → el pago queda `aprobado` con movimiento `aprobacion` (actor `pasarela`) y evento `pago.aprobado`.
   - `in_process` / `pending` / `authorized` → queda `pendiente` hasta el webhook.
   - `rejected` / `cancelled` → `422` y no se persiste nada.
   - Sin medio tokenizado → `422 Medio de pago tokenizado requerido`.
3. **Webhook:** Mercado Pago avisa a `POST /api/v1/pagos/webhooks/mercadopago` (sin JWT, oculto del OpenAPI). M7 valida la firma, **consulta el estado real** con `GET /v1/payments/{id}` y reutiliza el flujo del webhook oficial (bloqueo `FOR UPDATE`, idempotente).
4. **Reembolso:** `POST /api/v1/pagos/{id}/reembolsos` llama a `POST /v1/payments/{referencia}/refunds` (cuerpo `{}` para el total, `{"amount": ...}` para parciales). Los cobros en efectivo no pasan por Mercado Pago.

El token de una tarjeta de Checkout Bricks es de un solo uso: para pagar de nuevo hay que volver a cargar la tarjeta (o usar el flujo de *customers/cards* de Mercado Pago, fuera de este alcance).

El endpoint oficial `POST /api/v1/pagos/webhooks/pasarela` (con `X-Webhook-Secret`) no cambia.

## 4. Webhook en Render o en local

- **Render:** `https://m7-tarifas-pagos.onrender.com/api/v1/pagos/webhooks/mercadopago`.
- **Local:** exponer el puerto 8000 con un túnel HTTPS y usar esa URL en el panel y en `MP_NOTIFICATION_URL`:

  ```bash
  cloudflared tunnel --url http://localhost:8000
  # o
  ngrok http 8000
  ```

## 5. Tarjetas de prueba

Usar las tarjetas de prueba publicadas por Mercado Pago (Visa `4509 9535 6623 3704`, Mastercard `5031 7557 3453 0604`, vencimiento futuro, CVV `123`). El **nombre del titular** define el resultado:

| Titular | Resultado |
|---|---|
| `APRO` | Aprobado |
| `OTHE` | Rechazado por error general |
| `FUND` | Rechazado por fondos insuficientes |
| `CONT` | Pendiente |

Documento del titular: `DNI 12345678`.

## 6. Verificación

```bash
python -m pytest -q tests/test_mercadopago.py   # adaptador, servicios, webhook y RNF-19 con httpx.MockTransport
python scripts/exportar_openapi.py --check       # el contrato no cambia (26 operaciones oficiales)
cd frontend && npm test                          # empaquetado del token
```
