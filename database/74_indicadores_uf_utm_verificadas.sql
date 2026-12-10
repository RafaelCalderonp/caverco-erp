-- Marca si la UF (último día del mes) y la UTM (del mes) del período fueron
-- verificadas contra la fuente oficial o ingresadas a mano. Sin verificar, el
-- ERP no calcula liquidaciones del período.
ALTER TABLE erp.valores_uf_utm ADD COLUMN IF NOT EXISTS uf_verificada  BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE erp.valores_uf_utm ADD COLUMN IF NOT EXISTS utm_verificada BOOLEAN NOT NULL DEFAULT false;

-- Lo ya corregido a mano (ej. UF de noviembre 2026) se da por verificado.
UPDATE erp.valores_uf_utm SET uf_verificada = true WHERE fuente = 'MANUAL';
