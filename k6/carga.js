import http from "k6/http";
import { check, sleep } from "k6";
import { textSummary } from "https://jslib.k6.io/k6-summary/0.1.0/index.js";

const BASE_URL = __ENV.BASE_URL || "http://localhost:8000";
const VUS = parseInt(__ENV.VUS || "50");
const NIVEL = __ENV.NIVEL || `${VUS}vus`;

export const options = {
  stages: [
    { duration: "30s", target: VUS },
    { duration: "1m", target: VUS },
    { duration: "15s", target: 0 },
  ],
  tags: { nivel: NIVEL },
  summaryTrendStats: ["avg", "min", "med", "p(90)", "p(95)", "p(99)", "max"],
  thresholds: {
    http_req_failed: ["rate<0.01"], // menos de 1% de errores
    http_req_duration: ["p(95)<500"], // p95 (persentil) por debajo de 500 ms
  },
};

const VEHICULOS = ["auto", "moto"];

export default function () {
  // Escenario 1: estimar tarifa (operación principal del módulo)
  const payload = JSON.stringify({
    tipo_vehiculo: VEHICULOS[Math.floor(Math.random() * VEHICULOS.length)],
    distancia_km: Math.round((1 + Math.random() * 30) * 10) / 10,
    tiempo_min: Math.round((5 + Math.random() * 60) * 10) / 10,
  });
  const estimar = http.post(`${BASE_URL}/tarifas/estimar`, payload, {
    headers: { "Content-Type": "application/json" },
    tags: { endpoint: "estimar" },
  });
  check(estimar, { "estimar: status 200": (r) => r.status === 200 });

  // Escenario 2: consultar parámetros de tarifa
  const params = http.get(`${BASE_URL}/tarifas/parametros`, {
    tags: { endpoint: "parametros" },
  });
  check(params, { "parametros: status 200": (r) => r.status === 200 });

  sleep(1);
}

// Guarda el resumen de cada nivel en k6/resultados/<nivel>.json para el informe
export function handleSummary(data) {
  return {
    stdout: textSummary(data, { indent: " ", enableColors: true }),
    [`/scripts/resultados/${NIVEL}.json`]: JSON.stringify(data, null, 2),
  };
}
