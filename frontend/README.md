# Cliente web M7 — RNF-15

Interfaz responsive en React + TypeScript para las APIs de tarifas, medios de pago, pagos y liquidaciones.

## Desarrollo local

1. Levantá la API M7 en `http://localhost:8000`.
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

`VITE_API_URL` se define en `.env` y apunta a la API. Cambiá su valor si la API no está en `http://localhost:8000`.

## Pantallas

- Cliente: estimación de tarifa, consulta y administración de medios de pago, consulta de pagos.
- Conductor / operador: saldo y liquidaciones.

Los IDs se ingresan manualmente para demostración. En producción, integrá OIDC/Keycloak y derivá los IDs de la identidad autenticada; no confíes en valores ingresados como control de acceso.

Las operaciones notifican carga, confirmación, rechazo, cancelación y error. Los errores muestran `title`, `detail` y `X-Correlation-ID`; las consultas seguras ofrecen reintento con la misma `Idempotency-Key`.

## Verificación

```powershell
npm run build
npm run lint
npm test
```
