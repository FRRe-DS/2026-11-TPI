import http from "k6/http";
import { check, sleep } from "k6";
import { textSummary } from "https://jslib.k6.io/k6-summary/0.1.0/index.js";

const BASE_URL = __ENV.BASE_URL || "http://localhost:8000";
const VUS = parseInt(__ENV.VUS || "50");
const NIVEL = __ENV.NIVEL || `${VUS}vus-v1`;
const BEARER_TOKEN = __ENV.BEARER_TOKEN || "";
const INCLUIR_ESCRITURA = (__ENV.INCLUIR_ESCRITURA || "false").toLowerCase() === "true";
const RAMP_UP = __ENV.RAMP_UP || "30s";
const HOLD = __ENV.HOLD || "1m";
const RAMP_DOWN = __ENV.RAMP_DOWN || "15s";

export const options = {
  stages: [
    { duration: RAMP_UP, target: VUS },
    { duration: HOLD, target: VUS },
    { duration: RAMP_DOWN, target: 0 },
  ],
  tags: {
    nivel: NIVEL,
    contrato: "v1.1.0",
    escenario: INCLUIR_ESCRITURA ? "lectura_escritura" : "lectura",
  },
  summaryTrendStats: ["avg", "min", "med", "p(90)", "p(95)", "p(99)", "max"],
  thresholds: {
    http_req_failed: ["rate<0.01"], // menos de 1% de errores
    http_req_duration: ["p(95)<500"], // p95 por debajo de 500 ms
  },
};

const VEHICULOS = ["auto", "moto"];
const CLIENTE_ID_DEMO = "c1e00000-0000-4000-8000-000000000001";
const CONDUCTOR_ID_DEMO = "c0d00000-0000-4000-8000-000000000001";

function uuidv4() {
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    const v = c === "x" ? r : (r & 0x3) | 0x8;
    return v.toString(16);
  });
}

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
  const vehiculo = VEHICULOS[Math.floor(Math.random() * VEHICULOS.length)];
  const distancia = Math.round((1 + Math.random() * 30) * 10) / 10;
  const duracion = Math.round((5 + Math.random() * 60) * 10) / 10;

  // Escenario 1: estimar tarifa usando contrato oficial /api/v1/tarifas/estimaciones
  const estimar = http.post(
    `${BASE_URL}/api/v1/tarifas/estimaciones`,
    JSON.stringify({
      tipo_vehiculo: vehiculo,
      distancia_km: distancia,
      duracion_estimada_min: duracion,
    }),
    {
      headers: buildHeaders(),
      tags: { endpoint: "v1_estimar" },
    }
  );
  check(estimar, {
    "v1 estimar: status 200": (r) => r.status === 200,
    "v1 estimar: devuelve X-Correlation-ID": (r) =>
      Boolean(r.headers["X-Correlation-Id"] || r.headers["X-Correlation-ID"]),
  });

  // Escenario 2: consultar reglas activas paginadas /api/v1/tarifas/reglas
  const reglas = http.get(
    `${BASE_URL}/api/v1/tarifas/reglas?solo_activas=true&page=0&size=20`,
    {
      headers: buildHeaders(),
      tags: { endpoint: "v1_reglas" },
    }
  );
  check(reglas, {
    "v1 reglas: status 200": (r) => r.status === 200,
  });

  // Escenario 3 (opcional): recorrido transaccional crítico (tarifa final + pago idempotente)
  if (INCLUIR_ESCRITURA) {
    const viajeId = uuidv4();
    const tf = http.post(
      `${BASE_URL}/api/v1/tarifas/viajes/${viajeId}/tarifa-final`,
      JSON.stringify({
        tipo_vehiculo: vehiculo,
        distancia_real_km: distancia,
        duracion_real_min: duracion,
      }),
      {
        headers: buildHeaders(),
        tags: { endpoint: "v1_tarifa_final" },
      }
    );
    const tfOk = check(tf, {
      "v1 tarifa-final: status 201": (r) => r.status === 201,
    });

    if (tfOk) {
      const total = tf.json("desglose.total");
      const pago = http.post(
        `${BASE_URL}/api/v1/pagos`,
        JSON.stringify({
          viaje_id: viajeId,
          cliente_id: CLIENTE_ID_DEMO,
          beneficiario_id: CONDUCTOR_ID_DEMO,
          monto: total,
          metodo: "efectivo",
        }),
        {
          headers: buildHeaders({ "Idempotency-Key": `k6-pago-${viajeId}` }),
          tags: { endpoint: "v1_pago" },
        }
      );
      check(pago, {
        "v1 pago: status 201": (r) => r.status === 201,
      });
    }
  }

  sleep(1);
}

export function handleSummary(data) {
  return {
    stdout: textSummary(data, { indent: " ", enableColors: true }),
    [`/scripts/resultados/${NIVEL}.json`]: JSON.stringify(data, null, 2),
  };
}
