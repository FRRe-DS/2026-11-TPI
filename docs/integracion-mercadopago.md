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
| `PASARELA_PROVEEDOR` | `auto` | `auto` activa Mercado Pago si el host de la URL es `mercadopago.com` (o un subdominio) y hay token; `mercadopago` lo fuerza; `generica` lo desactiva. |
| `MP_ACCESS_TOKEN` | `TEST-...` | Access token del vendedor de prueba. Se redacta en los logs (RNF-19). |
| `MP_WEBHOOK_SECRET` | *(clave del panel)* | Si está definida, el webhook exige firma `x-signature` válida (si no, `401`). |
| `MP_NOTIFICATION_URL` | `https://m7-tarifas-pagos.onrender.com/api/v1/pagos/webhooks/mercadopago` | URL pública que se envía en cada pago. |
| `MP_CAPTURE_INMEDIATO` | `true` | `true`: cobro inmediato. `false`: pre-autorización y captura posterior. |
| `MP_DEFAULT_PAYER_EMAIL` | `comprador.m7.tpi@example.com` | Email del pagador (M7 no guarda emails reales, RNF-19). Tiene que ser un email válido con `@` (si no: `400 payer.email must be a valid email`). Si las credenciales de prueba son de la aplicación de tu cuenta **real**, no uses el email de un usuario de prueba: Mercado Pago no mezcla cuentas reales y de prueba y responde `403 Payer email forbidden` (4390). Usá un email genérico. |
| `HTTP_TIMEOUT_SEGUNDOS` | `6.0` | El Sandbox suele tardar más de 2 s; con el valor por defecto aparecen 503 por timeout. |

Frontend (`frontend/.env`):

| Variable | Descripción |
|---|---|
| `VITE_MP_PUBLIC_KEY` | Public key `TEST-...`. Con ella, la opción **Billetera virtual** es Mercado Pago y se vincula con el Brick. La opción **Tarjeta** siempre pide nombre y últimos 4 y genera un token de demo. Si está vacía (modo simulado, CI), la billetera también usa el alta simple, sin cargar ningún script externo. |
| `VITE_MP_PAYER_EMAIL` | Opcional. Email que se le pasa al Brick para que no muestre ese campo (por defecto `comprador.prueba@testuser.com`). No se usa al guardar la tarjeta: al cobrar, el backend manda `MP_DEFAULT_PAYER_EMAIL`. |

## 3. Flujo

1. **Vincular la billetera Mercado Pago:** en *Medios de pago → Agregar → Billetera virtual* aparece el Card Payment Brick al lado del formulario, con el botón **Guardar billetera** (no cobra nada). El nombre es opcional: si queda vacío se usa "Mercado Pago (<marca> <últimos 4>)", por ejemplo "Mercado Pago (Visa 3704)". Como el contrato no admite `ultimos_4` en billeteras, van solo en el nombre. Mercado Pago tokeniza la tarjeta en su iframe y el frontend llama a `POST /api/v1/medios-pago` con `tipo = billetera_virtual` y `token_pasarela = "mp|<card_token>|<payment_method_id>[|<issuer_id>]"`. El token nunca se devuelve en las respuestas.

   La opción **Tarjeta** es el alta de siempre (nombre y últimos 4, token de demo). Con Mercado Pago activo, cobrar con `metodo = tarjeta` usando una tarjeta de demo falla en Mercado Pago (token inválido): para cobrar de verdad en el Sandbox usá `metodo = billetera_virtual`.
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

## 6. Diagnóstico

Cada respuesta 4xx/5xx de Mercado Pago queda en el log como `WARNING` del logger `m7.clients.pasarela`, con el mensaje y los códigos de `cause` (redactado, sin tokens ni tarjetas). Errores frecuentes:

| Log | Causa |
|---|---|
| `400 payer.email must be a valid email` (4050) | `MP_DEFAULT_PAYER_EMAIL` sin formato de email. |
| `403 Payer email forbidden` (4390) | El pagador es un usuario de prueba y las credenciales son de una cuenta real. |
| `400 Invalid card_token_id` (3003) | El token de la tarjeta ya se usó o venció: volver a cargar la tarjeta. |

Los tests vacían las variables de Mercado Pago en `tests/conftest.py`, así que pasan aunque el `.env` local apunte al Sandbox.

## 7. Verificación

```bash
python -m pytest -q tests/test_mercadopago.py   # adaptador, servicios, webhook y RNF-19 con httpx.MockTransport
python scripts/exportar_openapi.py --check       # el contrato no cambia (26 operaciones oficiales)
cd frontend && npm test                          # empaquetado del token
```
