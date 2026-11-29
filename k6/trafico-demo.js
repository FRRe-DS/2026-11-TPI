// Tráfico de demostración para las métricas del M7.
// No es una prueba de carga: genera pocas solicitudes por segundo con una mezcla realista
// (estimaciones, pagos, reintentos idempotentes, rechazos, cancelaciones y reintegros)
// para que los paneles de negocio del dashboard muestren datos.
//
// Uso: docker compose run --rm k6 run -o opentelemetry /scripts/trafico-demo.js
import http from "k6/http";
import { check, sleep } from "k6";

const BASE_URL = __ENV.BASE_URL || "http://localhost:8000";
const JSON_HEADERS = { headers: { "Content-Type": "application/json" } };

export const options = {
  vus: Number(__ENV.VUS || 5),
  duration: __ENV.DURACION || "3m",
  tags: { nivel: "demo-metricas" },
};

const uuid = () => `${Date.now()}-${Math.random().toString(16).slice(2)}`;
// cliente_id y conductor_id son UUID (CHAR(36) en MySQL)
const uuidv4 = () =>
  "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    return (c === "x" ? r : (r & 0x3) | 0x8).toString(16);
  });
const post = (ruta, cuerpo) =>
  http.post(`${BASE_URL}${ruta}`, JSON.stringify(cuerpo), JSON_HEADERS);

export default function () {
  // Estimación de tarifa; 1 de cada 10 con un vehículo inválido
  const vehiculo =
    Math.random() < 0.1 ? "bici" : Math.random() < 0.5 ? "auto" : "moto";
  const estimacion = post("/tarifas/estimar", {
    tipo_vehiculo: vehiculo,
    distancia_km: Math.round(Math.random() * 300) / 10 + 1,
    tiempo_min: Math.round(Math.random() * 600) / 10 + 5,
  });
  if (vehiculo === "bici") {
    check(estimacion, {
      "estimación inválida rechazada (400)": (r) => r.status === 400,
    });
    sleep(1);
    return;
  }
  if (!check(estimacion, { "estimación ok": (r) => r.status === 200 })) {
    sleep(1); // la API no respondió: se reintenta en la próxima iteración
    return;
  }
  const total = estimacion.json("total");

  // Autorización del pago; 1 de cada 5 se reintenta con la misma idempotency_key
  const autorizacion = {
    viaje_id: `viaje-demo-${uuid()}`,
    cliente_id: uuidv4(),
    conductor_id: uuidv4(),
    tipo_vehiculo: vehiculo,
    monto_estimado: total,
    comision_pct: 15,
    idempotency_key: `auth-${uuid()}`,
  };
  const pago = post("/pagos/autorizar", autorizacion);
  if (!check(pago, { "autorización ok": (r) => r.status === 200 })) {
    sleep(1);
    return;
  }
  if (Math.random() < 0.2) post("/pagos/autorizar", autorizacion);
  const pagoId = pago.json("pago.id");

  const azar = Math.random();
  if (azar < 0.1) {
    // Viaje cancelado: cargo de cancelación
    post("/pagos/cancelar", {
      pago_id: pagoId,
      idempotency_key: `canc-${uuid()}`,
    });
  } else {
    post("/pagos/capturar", {
      pago_id: pagoId,
      monto_final: total,
      idempotency_key: `cap-${uuid()}`,
    });
    if (azar < 0.2) {
      // Reintegro parcial sobre un pago ya cobrado
      post("/pagos/reintegrar", {
        pago_id: pagoId,
        monto: Math.round(total * 0.2),
        motivo: "Demo",
        idempotency_key: `reint-${uuid()}`,
      });
    }
  }

  // 1 de cada 10 iteraciones intenta capturar un pago inexistente (rechazo)
  if (Math.random() < 0.1) {
    post("/pagos/capturar", {
      pago_id: "pago-inexistente",
      idempotency_key: `cap-${uuid()}`,
    });
  }
  sleep(1);
}
