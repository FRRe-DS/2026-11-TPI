-- init-db/01-init.sql
CREATE TABLE IF NOT EXISTS parametros_tarifa (
  tipo_vehiculo     ENUM('auto', 'moto') PRIMARY KEY,
  base              DECIMAL(12,2) NOT NULL CHECK (base >= 0),
  por_km            DECIMAL(12,2) NOT NULL CHECK (por_km >= 0),
  por_min           DECIMAL(12,2) NOT NULL CHECK (por_min >= 0),
  minima            DECIMAL(12,2) NOT NULL CHECK (minima >= 0),
  cargo_cancelacion DECIMAL(12,2) NOT NULL CHECK (cargo_cancelacion >= 0),
  comision_pct      DECIMAL(5,2)  NOT NULL CHECK (comision_pct BETWEEN 0 AND 100),
  actualizado_en    DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS medios_pago (
  id             CHAR(36) PRIMARY KEY DEFAULT (UUID()),
  cliente_id     CHAR(36) NOT NULL,
  tipo           VARCHAR(20) NOT NULL CHECK (tipo IN ('tarjeta', 'billetera', 'efectivo')),
  alias          VARCHAR(40) NOT NULL CHECK (CHAR_LENGTH(alias) BETWEEN 1 AND 40),
  ultimos4       VARCHAR(4) NULL CHECK (ultimos4 IS NULL OR ultimos4 REGEXP '^[0-9]{4}$'),
  predeterminado BOOLEAN NOT NULL DEFAULT FALSE,
  creado_en      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS liquidaciones (
  id              CHAR(36) PRIMARY KEY DEFAULT (UUID()),
  conductor_id    CHAR(36) NOT NULL,
  desde           DATETIME NOT NULL,
  hasta           DATETIME NOT NULL,
  cantidad_viajes INT NOT NULL,
  bruto           DECIMAL(12,2) NOT NULL DEFAULT 0,
  comision        DECIMAL(12,2) NOT NULL DEFAULT 0,
  neto            DECIMAL(12,2) NOT NULL DEFAULT 0,
  estado          VARCHAR(20) NOT NULL DEFAULT 'pendiente' CHECK (estado IN ('pendiente', 'pagada', 'fallida')),
  idempotency_key VARCHAR(255) NOT NULL UNIQUE,
  creado_en       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  actualizado_en  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS pagos (
  id             CHAR(36) PRIMARY KEY DEFAULT (UUID()),
  viaje_id       VARCHAR(255) NOT NULL UNIQUE,
  cliente_id     CHAR(36) NOT NULL,
  conductor_id   CHAR(36) NULL,
  medio_pago_id  CHAR(36) NULL,
  tipo_vehiculo  ENUM('auto', 'moto') NOT NULL,
  monto_estimado DECIMAL(12,2) NOT NULL,
  monto_final    DECIMAL(12,2) NULL,
  comision_pct   DECIMAL(5,2) NULL,
  estado         ENUM('autorizado', 'rechazado', 'capturado', 'cancelado_con_cargo', 'reintegrado_parcial', 'reintegrado') NOT NULL,
  capturado_en   DATETIME NULL,
  liquidacion_id CHAR(36) NULL,
  creado_en      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  actualizado_en DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  CONSTRAINT fk_pagos_medio_pago FOREIGN KEY (medio_pago_id) REFERENCES medios_pago (id),
  CONSTRAINT fk_pagos_liquidacion FOREIGN KEY (liquidacion_id) REFERENCES liquidaciones (id)
);

CREATE TABLE IF NOT EXISTS operaciones_financieras (
  id              CHAR(36) PRIMARY KEY DEFAULT (UUID()),
  pago_id         CHAR(36) NOT NULL,
  tipo            VARCHAR(30) NOT NULL CHECK (tipo IN ('autorizacion', 'rechazo', 'captura', 'cargo_cancelacion', 'reintegro')),
  monto           DECIMAL(12,2) NOT NULL CHECK (monto >= 0),
  resultado       VARCHAR(10) NOT NULL CHECK (resultado IN ('ok', 'rechazado')),
  motivo          VARCHAR(255) NULL,
  idempotency_key VARCHAR(255) NOT NULL UNIQUE,
  detalle         JSON NOT NULL,
  creado_en       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT fk_operaciones_pago FOREIGN KEY (pago_id) REFERENCES pagos (id)
);

-- Tarifas iniciales
INSERT INTO parametros_tarifa 
  (tipo_vehiculo, base, por_km, por_min, minima, cargo_cancelacion, comision_pct)
VALUES 
  ('auto', 500.00, 150.00, 50.00, 800.00, 400.00, 15.00),
  ('moto', 350.00, 100.00, 35.00, 500.00, 250.00, 12.00);

-- ============================================================================
-- Tablas del contrato oficial /api/v1/ (Etapa 1 - sin romper las existentes)
-- ============================================================================

CREATE TABLE IF NOT EXISTS reglas_tarifa (
  id                CHAR(36) PRIMARY KEY,
  tipo_vehiculo     ENUM('auto', 'moto') NOT NULL,
  tarifa_base       DECIMAL(12,2) NOT NULL CHECK (tarifa_base >= 0),
  precio_por_km     DECIMAL(12,2) NOT NULL CHECK (precio_por_km >= 0),
  precio_por_minuto DECIMAL(12,2) NOT NULL CHECK (precio_por_minuto >= 0),
  tarifa_minima     DECIMAL(12,2) NOT NULL CHECK (tarifa_minima >= 0),
  cargo_cancelacion DECIMAL(12,2) NOT NULL DEFAULT 0 CHECK (cargo_cancelacion >= 0),
  activa            BOOLEAN NOT NULL DEFAULT FALSE,
  creado_en         DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  actualizado_en    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS tarifas_finales (
  viaje_id       CHAR(36) PRIMARY KEY,
  regla_id       CHAR(36) NOT NULL,
  moneda         CHAR(3) NOT NULL DEFAULT 'ARS',
  desglose       JSON NOT NULL,
  calculada_en   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT fk_tarifas_finales_regla FOREIGN KEY (regla_id) REFERENCES reglas_tarifa (id)
);

CREATE TABLE IF NOT EXISTS liquidaciones_contrato (
  id                       CHAR(36) PRIMARY KEY,
  beneficiario_id          CHAR(36) NOT NULL,
  periodo_desde            DATE NOT NULL,
  periodo_hasta            DATE NOT NULL,
  pago_ids                 JSON NOT NULL,
  monto_bruto              DECIMAL(12,2) NOT NULL,
  comision_plataforma      DECIMAL(12,2) NOT NULL,
  cobrado_en_efectivo      DECIMAL(12,2) NOT NULL,
  monto_neto               DECIMAL(12,2) NOT NULL,
  moneda                   CHAR(3) NOT NULL DEFAULT 'ARS',
  estado                   VARCHAR(20) NOT NULL CHECK (estado IN ('pendiente', 'transferida', 'anulada')),
  referencia_transferencia VARCHAR(100) NULL,
  creada_en                DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  actualizada_en           DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS pagos_contrato (
  id                 CHAR(36) PRIMARY KEY,
  concepto           VARCHAR(30) NOT NULL CHECK (concepto IN ('viaje', 'cargo_cancelacion')),
  viaje_id           CHAR(36) NULL,
  reserva_id         CHAR(36) NULL,
  cliente_id         CHAR(36) NOT NULL,
  beneficiario_id    CHAR(36) NULL,
  monto              DECIMAL(12,2) NOT NULL CHECK (monto > 0),
  monto_reembolsado  DECIMAL(12,2) NOT NULL DEFAULT 0 CHECK (monto_reembolsado >= 0),
  moneda             CHAR(3) NOT NULL DEFAULT 'ARS',
  metodo             VARCHAR(20) NULL CHECK (metodo IS NULL OR metodo IN ('tarjeta', 'efectivo', 'billetera_virtual')),
  estado             VARCHAR(30) NOT NULL CHECK (estado IN ('pendiente', 'aprobado', 'rechazado', 'reembolsado_parcial', 'reembolsado')),
  referencia_externa VARCHAR(255) NULL,
  liquidacion_id     CHAR(36) NULL,
  creado_en          DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  actualizado_en     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  CONSTRAINT fk_pagos_contrato_liquidacion FOREIGN KEY (liquidacion_id) REFERENCES liquidaciones_contrato (id)
);

CREATE TABLE IF NOT EXISTS movimientos_pago (
  id       CHAR(36) PRIMARY KEY,
  pago_id  CHAR(36) NOT NULL,
  tipo     VARCHAR(30) NOT NULL CHECK (tipo IN ('registro', 'aprobacion', 'rechazo', 'reembolso')),
  monto    DECIMAL(12,2) NOT NULL CHECK (monto >= 0),
  fecha    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  actor    VARCHAR(100) NOT NULL,
  detalle  VARCHAR(500) NULL,
  CONSTRAINT fk_movimientos_pago FOREIGN KEY (pago_id) REFERENCES pagos_contrato (id)
);

CREATE TABLE IF NOT EXISTS reembolsos (
  id        CHAR(36) PRIMARY KEY,
  pago_id   CHAR(36) NOT NULL,
  monto     DECIMAL(12,2) NOT NULL CHECK (monto > 0),
  motivo    VARCHAR(500) NOT NULL,
  creado_en DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT fk_reembolsos_pago FOREIGN KEY (pago_id) REFERENCES pagos_contrato (id)
);

CREATE TABLE IF NOT EXISTS claves_idempotencia (
  clave          VARCHAR(255) PRIMARY KEY,
  endpoint       VARCHAR(255) NOT NULL,
  request_hash   CHAR(64) NOT NULL,
  estado         VARCHAR(20) NOT NULL CHECK (estado IN ('en_proceso', 'completada')),
  status_code    INT NULL,
  respuesta_json JSON NULL,
  creado_en      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  actualizado_en DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS medios_pago_contrato (
  id              CHAR(36) PRIMARY KEY,
  cliente_id      CHAR(36) NOT NULL,
  tipo            VARCHAR(20) NOT NULL CHECK (tipo IN ('tarjeta', 'billetera_virtual', 'efectivo')),
  token_pasarela  VARCHAR(255) NULL,
  ultimos_4       CHAR(4) NULL CHECK (ultimos_4 IS NULL OR ultimos_4 REGEXP '^[0-9]{4}$'),
  alias           VARCHAR(50) NULL,
  predeterminado  BOOLEAN NOT NULL DEFAULT FALSE,
  activo          BOOLEAN NOT NULL DEFAULT TRUE,
  creado_en       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  dado_de_baja_en DATETIME NULL
);

-- Semilla inicial de reglas_tarifa a partir de parametros_tarifa
INSERT INTO reglas_tarifa
  (id, tipo_vehiculo, tarifa_base, precio_por_km, precio_por_minuto, tarifa_minima, cargo_cancelacion, activa)
SELECT UUID(), tipo_vehiculo, base, por_km, por_min, minima, cargo_cancelacion, TRUE
FROM parametros_tarifa
WHERE NOT EXISTS (SELECT 1 FROM reglas_tarifa);
  