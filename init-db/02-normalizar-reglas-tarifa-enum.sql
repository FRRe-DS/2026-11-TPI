-- Align legacy volumes whose enum labels were created as uppercase.
ALTER TABLE reglas_tarifa
  MODIFY COLUMN tipo_vehiculo ENUM('auto', 'moto') NOT NULL;
