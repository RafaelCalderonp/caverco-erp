-- Metalsmart SpA usa la misma documentación de capacitaciones que
-- Instalaciones Arquitectónicas (RUT 77.868.358-K): se le copian todos los
-- procedimientos de Instalaciones (incluidos los propios, como PT-C-L y
-- MS-GR-PR*, y sus versiones editadas, como la Matriz de Riesgos aprobada
-- por Nalanda), reemplazando el nombre de la empresa en los textos. Es una
-- copia independiente: editar una empresa no afecta a la otra.
INSERT INTO erp.procedimientos_capacitacion
  (codigo, nombre, objetivo_general, objetivos_especificos, abreviatura, activo, empresa_rut_filtro)
SELECT
  p.codigo,
  p.nombre,
  regexp_replace(p.objetivo_general, 'Instalaciones (Industriales y )?Arquitect[oó]nicas SpA', m.razon_social, 'gi'),
  regexp_replace(p.objetivos_especificos, 'Instalaciones (Industriales y )?Arquitect[oó]nicas SpA', m.razon_social, 'gi'),
  p.abreviatura,
  p.activo,
  m.rut
FROM erp.procedimientos_capacitacion p
CROSS JOIN (
  SELECT rut, razon_social FROM erp.empresas WHERE razon_social ILIKE '%metal%smart%'
) m
WHERE p.empresa_rut_filtro = '77.868.358-K'
ON CONFLICT (codigo, empresa_rut_filtro) WHERE empresa_rut_filtro IS NOT NULL
DO UPDATE SET
  nombre                = EXCLUDED.nombre,
  objetivo_general      = EXCLUDED.objetivo_general,
  objetivos_especificos = EXCLUDED.objetivos_especificos,
  abreviatura           = EXCLUDED.abreviatura,
  activo                = EXCLUDED.activo;
