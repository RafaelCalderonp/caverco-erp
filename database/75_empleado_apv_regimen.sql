-- Régimen del APV: A (bonificación fiscal 15%, no rebaja la base del impuesto
-- único) o B (rebaja la base tributaria). Por defecto B, como se calculaba.
ALTER TABLE erp.empleados ADD COLUMN IF NOT EXISTS apv_regimen CHAR(1) NOT NULL DEFAULT 'B';
