-- Registro de Asistencia: nuevo estado PERMISO (permiso sin goce de sueldo,
-- movimiento de personal 4 en Previred).
DO $$
DECLARE r record;
BEGIN
  FOR r IN
    SELECT conname FROM pg_constraint
    WHERE conrelid = 'erp.registro_asistencia'::regclass
      AND contype = 'c'
      AND pg_get_constraintdef(oid) ILIKE '%estado%'
  LOOP
    EXECUTE format('ALTER TABLE erp.registro_asistencia DROP CONSTRAINT %I', r.conname);
  END LOOP;
END $$;

ALTER TABLE erp.registro_asistencia
  ADD CONSTRAINT registro_asistencia_estado_check
  CHECK (estado IN ('VERDE', 'ROJO', 'AUSENTE', 'LICENCIA', 'PERMISO'));
