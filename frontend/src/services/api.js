import axios from 'axios'

const BASE_URL = import.meta.env.VITE_API_URL || '/api/v1'
const api = axios.create({ baseURL: BASE_URL, timeout: 60000 })

// ── Keep-alive: evita cold start en Render free tier ─────────────────────────
;(function keepAlive() {
  const ping = () => axios.get(`${BASE_URL}/health`).catch(() => {})
  ping()
  setInterval(ping, 8 * 60 * 1000) // cada 8 min
})()

// ── Cache en memoria para catálogos estáticos (dura la sesión) ───────────────
const _cache = new Map()
function scopedKey(key) { return `${key}:${localStorage.getItem('empresaActualId') || ''}` }
function cached(key, fn) {
  const cacheKey = scopedKey(key)
  if (_cache.has(cacheKey)) return Promise.resolve({ data: _cache.get(cacheKey) })
  return fn().then(res => { _cache.set(cacheKey, res.data); return res })
}
function invalidate(key) { _cache.delete(scopedKey(key)) }
export function invalidarCatalogos() { _cache.clear() }

const SIN_SCOPE_EMPRESA = [
  '/empresas', '/auth', '/postulacion',
  '/catalogos/tipos-contrato', '/catalogos/motivos-termino', '/catalogos/tipos-anexo',
  '/catalogos/afp', '/catalogos/isapre',
]

api.interceptors.request.use(cfg => {
  const token = localStorage.getItem('token')
  if (token) cfg.headers.Authorization = `Bearer ${token}`

  const idEmpresa = localStorage.getItem('empresaActualId')
  if (idEmpresa && cfg.method === 'get' && !SIN_SCOPE_EMPRESA.some(p => cfg.url?.startsWith(p))) {
    cfg.params = { id_empresa: idEmpresa, ...cfg.params }
  }
  return cfg
})

api.interceptors.response.use(
  res => res,
  err => {
    if (err.response?.status === 401) {
      localStorage.removeItem('token')
      if (!location.pathname.startsWith('/login') && !location.pathname.startsWith('/postulacion')) location.href = '/login'
    }
    return Promise.reject(err)
  }
)

export const authApi = {
  login: (username, password) => {
    const form = new URLSearchParams()
    form.append('username', username)
    form.append('password', password)
    return api.post('/auth/login', form, { headers: { 'Content-Type': 'application/x-www-form-urlencoded' } })
  },
  me: () => api.get('/auth/me'),
  cambiarPassword: (passwordActual, passwordNueva) =>
    api.post('/auth/password', { password_actual: passwordActual, password_nueva: passwordNueva }),
}

export const usuariosApi = {
  list:   ()      => api.get('/auth/usuarios'),
  get:    (id)    => api.get(`/auth/usuarios/${id}`),
  create: (data)  => api.post('/auth/usuarios', data),
  update: (id, d) => api.patch(`/auth/usuarios/${id}`, d),
  delete: (id)    => api.delete(`/auth/usuarios/${id}`),
  resetPassword: (id, passwordNueva) => api.post(`/auth/usuarios/${id}/reset-password`, { password_nueva: passwordNueva }),
}

export const empresasApi = {
  list:   ()      => api.get('/empresas'),
  get:    (id)     => api.get(`/empresas/${id}`),
  create: (data)   => api.post('/empresas', data),
  update: (id, d)  => api.patch(`/empresas/${id}`, d),
}

export const empleadosApi = {
  list:   (params) => api.get('/empleados', { params }),
  stats:  ()       => api.get('/empleados/stats'),
  get:    (id)     => api.get(`/empleados/${id}`),
  update: (id, d)  => api.patch(`/empleados/${id}`, d),
  delete: (id)     => api.delete(`/empleados/${id}`),
  eliminarDefinitivo: (id) => api.delete(`/empleados/${id}/definitivo`),
  alertasPendientes: (idEmpresa) => api.get('/empleados/alertas-pendientes', { params: { id_empresa: idEmpresa } }),
}

export const departamentosApi = {
  list:   () => api.get('/departamentos'),
  create: (d) => api.post('/departamentos', d),
}

export const licenciasApi = {
  list:   (idEmp)     => api.get(`/empleados/${idEmp}/licencias`),
  create: (idEmp, d)  => api.post(`/empleados/${idEmp}/licencias`, d),
  update: (idEmp, id, d) => api.patch(`/empleados/${idEmp}/licencias/${id}`, d),
}

export default api

export const liquidacionesApi = {
  calcular:        (data)         => api.post('/liquidaciones/calcular', data),
  emitir:          (data)         => api.post('/liquidaciones/emitir', data),
  listarPeriodo:   (periodo, params) => api.get(`/liquidaciones/periodo/${periodo}`, { params }),
  listarEmpleado:  (idEmp)        => api.get(`/liquidaciones/empleado/${idEmp}`),
  get:             (id)           => api.get(`/liquidaciones/${id}`),
  marcarPagada:    (id)           => api.patch(`/liquidaciones/${id}/pagar`),
  eliminar:        (id)           => api.delete(`/liquidaciones/${id}`),
  recalcular:      (id)           => api.post(`/liquidaciones/${id}/recalcular`),
  indicadores:     (periodo)      => api.get(`/liquidaciones/indicadores/${periodo}`),
  refrescarIndicadores: (periodo) => api.post(`/liquidaciones/indicadores/${periodo}/refrescar`),
  corregirUf: (periodo, valor_uf) => api.patch(`/liquidaciones/indicadores/${periodo}/uf`, { valor_uf }),
  corregirUtm: (periodo, valor_utm) => api.patch(`/liquidaciones/indicadores/${periodo}/uf`, { valor_utm }),
  recalcularAportesPatronales: (periodo) => api.post('/liquidaciones/recalcular-aportes-patronales', null, { params: { periodo } }),
  getAsistencia: (periodo, centro_costo_id) => api.get(`/liquidaciones/asistencia/${periodo}`, { params: centro_costo_id ? { centro_costo_id } : {} }),
  resumenDescuentos: (periodo) => api.get(`/liquidaciones/periodo/${periodo}/resumen-descuentos`),
  licencias: (periodo, id_empresa) => api.get(`/liquidaciones/periodo/${periodo}/licencias`, { params: id_empresa ? { id_empresa } : {} }),
  patchAsistencia: (periodo, id_empleado, dia, estado) => api.patch(`/liquidaciones/asistencia/${periodo}/celda`, { id_empleado, dia, estado }),
  guardarAsistencia: (periodo, celdas) => api.post(`/liquidaciones/asistencia/${periodo}/guardar`, { celdas }),
  exportarPrevired:            (periodo) =>
    api.get(`/liquidaciones/periodo/${periodo}/export/previred`, { responseType: 'blob' }),
  exportarLibroRemuneraciones: (periodo) =>
    api.get(`/liquidaciones/periodo/${periodo}/export/libro-remuneraciones`, { responseType: 'blob' }),
  cerrarPeriodo:   (periodo) => api.post(`/liquidaciones/periodo/${periodo}/cerrar`),
  reabrirPeriodo:  (periodo) => api.post(`/liquidaciones/periodo/${periodo}/reabrir`),
  calcularFiniquito: (data) => api.post('/liquidaciones/finiquito/calcular', data),
  descargarWord: (id) => api.get(`/liquidaciones/${id}/word`, { responseType: 'blob' }),
  descargarComprobanteEfectivo: (id) => api.get(`/liquidaciones/${id}/comprobante-efectivo/word`, { responseType: 'blob' }),
  descargarWordCC: (periodo, ccId) => api.get(`/liquidaciones/periodo/${periodo}/cc/${ccId}/word`, { responseType: 'blob' }),
}

export const contratosApi = {
  list:        (params)        => api.get('/contratos', { params }),
  duplicadosVigentes: (id_empresa) => api.get('/contratos/duplicados-vigentes', { params: id_empresa ? { id_empresa } : {} }),
  get:         (id)            => api.get(`/contratos/${id}`),
  getFull:     (id)            => api.get(`/contratos/${id}/full`),
  create:      (data)          => api.post('/contratos', data),
  crearConTrabajador: (data)   => api.post('/contratos/con-trabajador', data),
  update:      (id, d)         => api.patch(`/contratos/${id}`, d),
  delete:      (id)            => api.delete(`/contratos/${id}`),
  finiquitar:  (id, params)    => api.post(`/contratos/${id}/finiquitar`, null, { params }),
  descargarWord: (id, formato = 'A') => api.get(`/contratos/${id}/word`, { params: { formato }, responseType: 'blob' }),
  anexos: {
    list:   (idContrato)       => api.get(`/contratos/${idContrato}/anexos`),
    create: (idContrato, d)    => api.post(`/contratos/${idContrato}/anexos`, d),
    descargarWord: (idContrato, idAnexo) => api.get(`/contratos/${idContrato}/anexos/${idAnexo}/word`, { responseType: 'blob' }),
  },
  documentos: {
    list:   (idContrato)       => api.get(`/contratos/${idContrato}/documentos`),
    create: (idContrato, d)    => api.post(`/contratos/${idContrato}/documentos`, d),
  },
  requisitosObra: {
    list:   (idContrato)       => api.get(`/contratos/${idContrato}/requisitos-obra`),
    create: (idContrato, d)    => api.post(`/contratos/${idContrato}/requisitos-obra`, d),
    update: (id, d)            => api.patch(`/contratos/requisitos-obra/${id}`, d),
  },
  entregasEpp: {
    list:          (idContrato)          => api.get(`/contratos/${idContrato}/entregas-epp`),
    siguienteFolio:(idContrato)          => api.get(`/contratos/${idContrato}/entregas-epp/siguiente-folio`),
    create:        (idContrato, d)       => api.post(`/contratos/${idContrato}/entregas-epp`, d),
    word:          (idContrato, eppId)   => api.get(`/contratos/${idContrato}/entregas-epp/${eppId}/word`, { responseType: 'blob' }),
  },
  reglamento: {
    word: (idContrato, fecha) => api.get(
      `/contratos/${idContrato}/reglamento-interno/word`,
      { params: fecha ? { fecha_entrega: fecha } : {}, responseType: 'blob' }
    ),
  },
  certificadoAntiguedad: {
    word: (idContrato, ciudad, fechaEmision, firmanteNombre, firmanteCargo) => api.get(
      `/contratos/${idContrato}/certificado-antiguedad/word`,
      { params: { ciudad, fecha_emision: fechaEmision, firmante_nombre: firmanteNombre, firmante_cargo: firmanteCargo }, responseType: 'blob' }
    ),
  },
  amonestacion: {
    word: (idContrato, motivo, descripcion, fecha) => api.get(
      `/contratos/${idContrato}/amonestacion/word`,
      { params: { motivo, descripcion, fecha }, responseType: 'blob' }
    ),
  },
  cartaDespido: {
    word: (idContrato, params) => api.get(
      `/contratos/${idContrato}/carta-despido/word`,
      { params, responseType: 'blob' }
    ),
  },
  finiquito: {
    word: (idContrato, params) => api.get(
      `/contratos/${idContrato}/finiquito/word`,
      { params, responseType: 'blob' }
    ),
  },
  pactosHorasExtra: {
    list:   (idContrato)              => api.get(`/contratos/${idContrato}/pactos-horas-extra`),
    create: (idContrato, d)           => api.post(`/contratos/${idContrato}/pactos-horas-extra`, d),
    word:   (idContrato, pactoId)     => api.get(`/contratos/${idContrato}/pactos-horas-extra/${pactoId}/word`, { responseType: 'blob' }),
  },
  finiquitosDtPendientes: (idObra) => api.get(`/contratos/obra/${idObra}/finiquitos-dt-pendientes`),
  finiquitosDtCsv: (idObra, ticket, idsContrato) => api.get(
    `/contratos/obra/${idObra}/finiquitos-dt-csv`,
    { params: { ticket, ids_contrato: idsContrato }, responseType: 'blob',
      paramsSerializer: { indexes: null } }
  ),
}

export const catalogosApi = {
  tiposContrato:  () => cached('tipos-contrato',  () => api.get('/catalogos/tipos-contrato')),
  motivosTermino: () => cached('motivos-termino', () => api.get('/catalogos/motivos-termino')),
  tiposAnexo:     () => cached('tipos-anexo',     () => api.get('/catalogos/tipos-anexo')),
  obras:          () => cached('obras',            () => api.get('/catalogos/obras')),
  crearObra:      (d) => api.post('/catalogos/obras', d).then(r => { invalidate('obras'); return r }),
  actualizarObra: (id, d) => api.patch(`/catalogos/obras/${id}`, d).then(r => { invalidate('obras'); return r }),
  eliminarObra:   (id) => api.delete(`/catalogos/obras/${id}`).then(r => { invalidate('obras'); return r }),
  cargos:         () => cached('cargos',           () => api.get('/catalogos/cargos')),
  crearCargo:      (d) => api.post('/catalogos/cargos', d).then(r => { invalidate('cargos'); return r }),
  actualizarCargo: (id, d) => api.patch(`/catalogos/cargos/${id}`, d).then(r => { invalidate('cargos'); return r }),
  eliminarCargo:   (id) => api.delete(`/catalogos/cargos/${id}`).then(r => { invalidate('cargos'); return r }),
  centrosCosto:   () => cached('centros-costo',    () => api.get('/catalogos/centros-costo')),
  centrosCostoConInactivos: () => api.get('/catalogos/centros-costo', { params: { incluir_inactivos: true } }),
  crearCentroCosto:      (d) => api.post('/catalogos/centros-costo', d).then(r => { invalidate('centros-costo'); return r }),
  actualizarCentroCosto: (id, d) => api.patch(`/catalogos/centros-costo/${id}`, d).then(r => { invalidate('centros-costo'); return r }),
  eliminarCentroCosto:   (id) => api.delete(`/catalogos/centros-costo/${id}`).then(r => { invalidate('centros-costo'); return r }),
  afp:            () => cached('afp',              () => api.get('/catalogos/afp')),
  isapre:         () => cached('isapre',           () => api.get('/catalogos/isapre')),
  prevencionistas:        () => cached('prevencionistas', () => api.get('/catalogos/prevencionistas')),
  crearPrevencionista:    (d) => api.post('/catalogos/prevencionistas', d).then(r => { invalidate('prevencionistas'); return r }),
  actualizarPrevencionista: (id, d) => api.patch(`/catalogos/prevencionistas/${id}`, d).then(r => { invalidate('prevencionistas'); return r }),
  eliminarPrevencionista: (id) => api.delete(`/catalogos/prevencionistas/${id}`).then(r => { invalidate('prevencionistas'); return r }),
}

export const credencialesApi = {
  list:    (idEmpresa)            => api.get(`/empresas/${idEmpresa}/credenciales`),
  guardar: (idEmpresa, tipo, data) => api.put(`/empresas/${idEmpresa}/credenciales/${tipo}`, data),
  eliminar:(idEmpresa, tipo)      => api.delete(`/empresas/${idEmpresa}/credenciales/${tipo}`),
}

export const capacitacionesApi = {
  procedimientos:  (empresaRut) => api.get('/procedimientos-capacitacion', { params: empresaRut ? { empresa_rut: empresaRut } : {} }),
  list:    (idEmpresa) => api.get(`/empresas/${idEmpresa}/capacitaciones`),
  create:  (idEmpresa, data) => api.post(`/empresas/${idEmpresa}/capacitaciones`, data),
  get:     (idEmpresa, id) => api.get(`/empresas/${idEmpresa}/capacitaciones/${id}`),
  update:  (idEmpresa, id, data) => api.put(`/empresas/${idEmpresa}/capacitaciones/${id}`, data),
  delete:  (idEmpresa, id) => api.delete(`/empresas/${idEmpresa}/capacitaciones/${id}`),
  word:         (idEmpresa, id) => api.get(`/empresas/${idEmpresa}/capacitaciones/${id}/word`,          { responseType: 'blob' }),
  wordArchimet: (idEmpresa, id) => api.get(`/empresas/${idEmpresa}/capacitaciones/${id}/word-archimet`, { responseType: 'blob' }),
  irl:          (idEmpresa, data) => api.post(`/empresas/${idEmpresa}/irl/word`, data, { responseType: 'blob' }),
}

export const planCuentasApi = {
  list:      (idEmpresa, incluirInactivas) =>
    api.get(`/empresas/${idEmpresa}/plan-cuentas`, { params: incluirInactivas ? { incluir_inactivas: true } : {} }),
  crear:     (idEmpresa, data) => api.post(`/empresas/${idEmpresa}/plan-cuentas`, data),
  actualizar:(idEmpresa, id, data) => api.put(`/empresas/${idEmpresa}/plan-cuentas/${id}`, data),
  activar:   (idEmpresa, id, activa) => api.patch(`/empresas/${idEmpresa}/plan-cuentas/${id}/activar`, null, { params: { activa } }),
  eliminar:  (idEmpresa, id) => api.delete(`/empresas/${idEmpresa}/plan-cuentas/${id}`),
}

export const plantillasApi = {
  listar:          (idEmpresa, tipo) =>
    api.get(`/empresas/${idEmpresa}/plantillas-contabilizacion`, { params: tipo ? { tipo } : {} }),
  crear:           (idEmpresa, data) =>
    api.post(`/empresas/${idEmpresa}/plantillas-contabilizacion`, data),
  actualizar:      (idEmpresa, id, data) =>
    api.put(`/empresas/${idEmpresa}/plantillas-contabilizacion/${id}`, data),
  eliminar:        (idEmpresa, id) =>
    api.delete(`/empresas/${idEmpresa}/plantillas-contabilizacion/${id}`),
  rutsRcv:         (idEmpresa, periodo, operacion) =>
    api.get(`/empresas/${idEmpresa}/plantillas-contabilizacion/ruts-rcv`, { params: { periodo, operacion } }),
  generarAsientos: (idEmpresa, data) =>
    api.post(`/empresas/${idEmpresa}/plantillas-contabilizacion/generar-asientos`, data),
}

export const libroDiarioApi = {
  listar:          (idEmpresa, periodo, params) =>
    api.get(`/empresas/${idEmpresa}/libro-diario`, { params: { periodo, ...params } }),
  crear:           (idEmpresa, data) =>
    api.post(`/empresas/${idEmpresa}/libro-diario`, data),
  obtener:         (idEmpresa, id) =>
    api.get(`/empresas/${idEmpresa}/libro-diario/${id}`),
  contabilizar:    (idEmpresa, id) =>
    api.post(`/empresas/${idEmpresa}/libro-diario/${id}/contabilizar`),
  eliminar:        (idEmpresa, id) =>
    api.delete(`/empresas/${idEmpresa}/libro-diario/${id}`),
  balance8Columnas:(idEmpresa, periodo, periodoHasta) =>
    api.get(`/empresas/${idEmpresa}/libro-diario/balance-8-columnas`, {
      params: { periodo, periodo_hasta: periodoHasta },
    }),
  estadoResultados:(idEmpresa, periodo, periodoHasta) =>
    api.get(`/empresas/${idEmpresa}/libro-diario/estado-resultados`, {
      params: { periodo, periodo_hasta: periodoHasta },
    }),
  balanceClasificado:(idEmpresa, periodo) =>
    api.get(`/empresas/${idEmpresa}/libro-diario/balance-clasificado`, { params: { periodo } }),
  rentaLiquida:(idEmpresa, anio) =>
    api.get(`/empresas/${idEmpresa}/libro-diario/renta-liquida`, { params: { anio } }),
}

export const remuneracionesContabilidadApi = {
  obtenerConfig: (idEmpresa) =>
    api.get(`/empresas/${idEmpresa}/remuneraciones-contabilidad/config`),
  guardarConfig: (idEmpresa, data) =>
    api.put(`/empresas/${idEmpresa}/remuneraciones-contabilidad/config`, data),
  estadoPeriodo: (idEmpresa, periodo) =>
    api.get(`/empresas/${idEmpresa}/remuneraciones-contabilidad/periodo/${periodo}`),
  generarProvision: (idEmpresa, periodo) =>
    api.post(`/empresas/${idEmpresa}/remuneraciones-contabilidad/periodo/${periodo}/generar-provision`),
  generarPago: (idEmpresa, periodo) =>
    api.post(`/empresas/${idEmpresa}/remuneraciones-contabilidad/periodo/${periodo}/generar-pago`),
}

export const contabilidadApi = {
  listarRcv: (idEmpresa, periodo, operacion) =>
    api.get(`/empresas/${idEmpresa}/contabilidad/rcv`, { params: { periodo, operacion } }),
  importarRcv: (idEmpresa, periodo, operacion, periodoHasta) =>
    api.post(`/empresas/${idEmpresa}/contabilidad/rcv/importar`, { periodo, periodo_hasta: periodoHasta || undefined, operacion }),
  estadoImportRcv: (idEmpresa, jobId) =>
    api.get(`/empresas/${idEmpresa}/contabilidad/rcv/importar/${jobId}`),
  cargarArchivoRcv: (idEmpresa, operacion, archivos) => {
    const form = new FormData()
    form.append('operacion', operacion)
    Array.from(archivos).forEach(f => form.append('archivos', f))
    return api.post(`/empresas/${idEmpresa}/contabilidad/rcv/cargar-archivo`, form, {
      headers: { 'Content-Type': 'multipart/form-data' },
    })
  },
  libro: (idEmpresa, periodo, operacion) =>
    api.get(`/empresas/${idEmpresa}/contabilidad/rcv/libro`, { params: { periodo, operacion } }),
  exportarLibro: (idEmpresa, periodo, operacion) =>
    api.get(`/empresas/${idEmpresa}/contabilidad/rcv/libro/export`, { params: { periodo, operacion }, responseType: 'blob' }),
}

export const enlacesPostulacionApi = {
  listar:    (idEmpresa) => api.get(`/empresas/${idEmpresa}/solicitudes-contrato/enlaces`),
  crear:     (idEmpresa, nombreReferencia) =>
    api.post(`/empresas/${idEmpresa}/solicitudes-contrato/enlaces`, { nombre_referencia: nombreReferencia || undefined }),
  actualizar: (idEmpresa, idEnlace, activo) =>
    api.patch(`/empresas/${idEmpresa}/solicitudes-contrato/enlaces/${idEnlace}`, { activo }),
  eliminar:  (idEmpresa, idEnlace) =>
    api.delete(`/empresas/${idEmpresa}/solicitudes-contrato/enlaces/${idEnlace}`),
}

export const postulacionesContratoApi = {
  listar:  (idEmpresa) => api.get(`/empresas/${idEmpresa}/solicitudes-contrato/postulaciones`),
  eliminar: (idEmpresa, idPostulacion) =>
    api.delete(`/empresas/${idEmpresa}/solicitudes-contrato/postulaciones/${idPostulacion}`),
  marcarConvertida: (idEmpresa, idPostulacion, idEmpleado) =>
    api.post(`/empresas/${idEmpresa}/solicitudes-contrato/postulaciones/${idPostulacion}/marcar-convertida`, null, { params: { id_empleado: idEmpleado } }),
}

export const postulacionApi = {
  obtener: (token) => api.get(`/postulacion/${token}`),
  enviar:  (token, datos) => api.post(`/postulacion/${token}`, datos),
}
