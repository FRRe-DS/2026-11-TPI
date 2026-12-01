import http from "k6/http";
import { check, sleep } from "k6";
import { textSummary } from "https://jslib.k6.io/k6-summary/0.1.0/index.js";

const BASE_URL = __ENV.BASE_URL || "http://localhost:8000";
const VUS = parseInt(__ENV.VUS || "50");
const NIVEL = __ENV.NIVEL || `${VUS}vus-v1`;
const BEARER_TOKEN = __ENV.BEARER_TOKEN || "";

export const options = {
  stages: [
    { duration: "30s", target: VUS },
    { duration: "1m", target: VUS },
    { duration: "15s", target: 0 },
  ],
  tags: { nivel: NIVEL, contrato: "v1" },
  summaryTrendStats: ["avg", "min", "med", "p(90)", "p(95)", "p(99)", "max"],
  thresholds: {
    http_req_failed: ["rate<0.01"], // menos de 1% de errores
    http_req_duration: ["p(95)<500"], // p95 por debajo de 500 ms
  },
};

const VEHICULOS = ["auto", "moto"];

function buildHeaders(extra = {}) {
  const headers = {
    "Content-Type": "application/json",
    "X-Correlation-ID": `k6-v1-${__VU}-${__ITER}`,
    ...extra,
  };
  if (BEARER_TOKEN) {
    headers.Authorization = `Bearer ${BEARER_TOKEN}`;
  }
  return headers;
}

export default function () {
  // Escenario 1: estimar tarifa usando contrato oficial /api/v1/tarifas/estimaciones
  const payload = JSON.stringify({
    tipo_vehiculo: VEHICULOS[Math.floor(Math.random() * VEHICULOS.length)],
    distancia_km: Math.round((1 + Math.random() * 30) * 10) / 10,
    duracion_estimada_min: Math.round((5 + Math.random() * 60) * 10) / 10,
  });

  const estimar = http.post(`${BASE_URL}/api/v1/tarifas/estimaciones`, payload, {
    headers: buildHeaders(),
    tags: { endpoint: "v1_estimar" },
  });
  check(estimar, {
    "v1 estimar: status 200": (r) => r.status === 200,
    "v1 estimar: devuelve X-Correlation-ID": (r) => Boolean(r.headers["X-Correlation-Id"] || r.headers["X-Correlation-ID"]),
  });

  // Escenario 2: consultar reglas activas paginadas /api/v1/tarifas/reglas
  const reglas = http.get(`${BASE_URL}/api/v1/tarifas/reglas?solo_activas=true&page=0&size=20`, {
    headers: buildHeaders(),
    tags: { endpoint: "v1_reglas" },
  });
  check(reglas, {
    "v1 reglas: status 200": (r) => r.status === 200,
  });

  sleep(1);
}

export function handleSummary(data) {
  return {
    stdout: textSummary(data, { indent: " ", enableColors: true }),
    [`/scripts/resultados/${NIVEL}.json`]: JSON.stringify(data, null, 2),
  };
}
