# Cliente web M7 — RNF-15

Interfaz responsive en React + TypeScript para las APIs de tarifas, medios de pago, pagos y liquidaciones.

## Desarrollo local

1. Levantá la API M7 en `http://127.0.0.1:8000`.
2. Desde esta carpeta, instalá las dependencias y configurá la URL de la API:

   ```powershell
   npm install
   Copy-Item .env.example .env
   ```

3. Iniciá Vite:

   ```powershell
   npm run dev
   ```

   Abrí [http://127.0.0.1:3000](http://127.0.0.1:3000). El puerto es estricto para coincidir con `m7-pantalla`; si está ocupado, Vite informa el error en vez de cambiarlo silenciosamente.

`VITE_API_URL` se define en `.env` y apunta a la API. Cambiá su valor si la API no está en `http://127.0.0.1:8000`.

## Pantallas

El diseño sigue la maqueta "M7 Tarifas y Pagos": menú fijo a la izquierda, una columna de trabajo y, en el teléfono, barra superior con menú desplegable.

- **Cliente** (`cliente1`): estimar viaje, medios de pago (alta, predeterminado, baja) y mis pagos con filtros por estado.
- **Conductor** (`conductor1`): mi saldo y liquidaciones.
- **Operador** (`operador1`): liquidaciones y saldos de cualquier conductor; generar, marcar transferida y anular.

Las cuentas usan IDs fijos de demostración definidos en `src/App.tsx`: el cliente (`11111111-…`) y conductor1 (`22222222-…`) son los usuarios `cliente-e2e` y `conductor-e2e` de `realm-config/ds-2026-realm.json`; conductor2 (`44444444-…`) es solo de demo. En producción, integrá OIDC/Keycloak y derivá los IDs de la identidad autenticada. La API debe correr con `AUTH_DISABLED=true` mientras el front no tenga login.

Al agregar una tarjeta o billetera, el front genera un `token_pasarela` de prueba (`tok_demo_…`): en una integración real lo entrega la pasarela.

### Respuesta del servidor (simulador)

El selector de la barra lateral permite mostrar los estados de error sin romper la API:

- **Normal**: las solicitudes van directo a la API M7.
- **Rechazo**: el navegador responde un 4xx de regla de negocio (RFC 9457) sin llamar a la API.
- **Falla temporal**: el primer intento responde 503; **Reintentar** reenvía la misma `Idempotency-Key` y llega a la API real.

Los errores muestran `title`, `detail`, recurso, `X-Request-Id` e `Idempotency-Key`. Cada solicitud manda el mismo UUID en `X-Request-Id` (contrato oficial) y `X-Correlation-ID` (RNF-14).

El formulario de medios de pago evita duplicados antes de llamar a la API: no deja registrar un segundo efectivo ni una tarjeta con los mismos últimos 4 dígitos y el mismo alias que una vigente. Las listas se piden con `size=100`, el máximo del contrato. Las consultas y la estimación se pueden cancelar.

## Verificación

```powershell
npm run build
npm run lint
npm test
```
