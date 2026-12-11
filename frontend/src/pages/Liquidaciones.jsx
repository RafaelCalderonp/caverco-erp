import { useState, useEffect, useRef, useMemo, Fragment } from 'react'
import { Link } from 'react-router-dom'
import { liquidacionesApi, empleadosApi, catalogosApi, remuneracionesContabilidadApi } from '../services/api'
import { useEmpresa } from '../context/EmpresaContext'
import { useAuth } from '../context/AuthContext'

const PERIODOS = (() => {
  const arr = []
  const now = new Date()
  for (let i = 0; i < 12; i++) {
    const d = new Date(now.getFullYear(), now.getMonth() - i, 1)
    arr.push(`${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}`)
  }
  return arr
})()

// El ciclo de remuneraciones va del 21 de un mes al 20 del siguiente: hasta
// el día 20 corresponde liquidar el mes recién vencido (el anterior al
// actual); desde el día 21 ya corresponde el mes en curso.
const PERIODO_DEFAULT = (() => {
  const now = new Date()
  const offset = now.getDate() <= 20 ? 1 : 0
  const d = new Date(now.getFullYear(), now.getMonth() - offset, 1)
  return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}`
})()

const fmt = n => n != null ? `$${Number(n).toLocaleString('es-CL')}` : '—'
const fmt2 = n => { const [int, dec] = Number(n).toFixed(2).split('.'); return `$${int.replace(/\B(?=(\d{3})+(?!\d))/g, '.')},${dec}` }
const estadoBadge = e => ({
  BORRADOR: 'badge-gray', EMITIDA: 'badge-blue', PAGADA: 'badge-green'
}[e] || 'badge-gray')

// Estilos compactos de la tabla "lista" de liquidaciones
const thLiqStyle    = { padding: '5px 6px', whiteSpace: 'nowrap' }
const tdLiqStyle     = { padding: '3px 6px' }
const btnLiqStyle    = { fontSize: 10.5, padding: '2px 6px' }

// ── Filtro tipo Excel (dropdown: ordenar A-Z/Z-A + checklist de valores) ──
function ExcelColumnFilter({ label, valores, seleccionados, onCambiarSeleccion, onOrdenar }) {
  const [abierto, setAbierto] = useState(false)
  const [busqueda, setBusqueda] = useState('')
  const ref = useRef(null)

  useEffect(() => {
    if (!abierto) return
    const onClickFuera = e => { if (ref.current && !ref.current.contains(e.target)) setAbierto(false) }
    document.addEventListener('mousedown', onClickFuera)
    return () => document.removeEventListener('mousedown', onClickFuera)
  }, [abierto])

  const activo = seleccionados !== null && seleccionados.size < valores.length
  const visibles = busqueda ? valores.filter(v => v.toLowerCase().includes(busqueda.toLowerCase())) : valores
  const todosMarcados = visibles.length > 0 && visibles.every(v => seleccionados === null || seleccionados.has(v))

  function aplicar(set) {
    onCambiarSeleccion(set.size === valores.length ? null : set)
  }
  function toggleTodo() {
    const base = seleccionados === null ? new Set(valores) : new Set(seleccionados)
    if (todosMarcados) visibles.forEach(v => base.delete(v))
    else visibles.forEach(v => base.add(v))
    aplicar(base)
  }
  function toggleValor(v) {
    const base = seleccionados === null ? new Set(valores) : new Set(seleccionados)
    if (base.has(v)) base.delete(v); else base.add(v)
    aplicar(base)
  }

  return (
    <div ref={ref} style={{position:'relative', display:'inline-block'}}>
      <button type="button" onClick={() => setAbierto(o => !o)}
        title={`Filtrar / ordenar ${label}`}
        style={{
          border:'1px solid var(--gray-300)', borderRadius:3, background: activo ? 'var(--primary-lt,#dbeafe)' : '#fff',
          color: activo ? 'var(--primary,#1a56db)' : 'var(--gray-500)', cursor:'pointer',
          fontSize:9, lineHeight:1, padding:'2px 3px', marginLeft:4, verticalAlign:'middle',
        }}>▾</button>
      {abierto && (
        <div style={{
          position:'absolute', top:'100%', left:0, zIndex:50, background:'#fff',
          border:'1px solid var(--gray-300)', borderRadius:6, boxShadow:'0 4px 16px rgba(0,0,0,.15)',
          padding:8, width:190, textAlign:'left', fontWeight:400, textTransform:'none', letterSpacing:'normal',
        }}>
          <button type="button" onClick={() => { onOrdenar(1); setAbierto(false) }} style={popupItemStyle}>A→Z Ordenar de A a Z</button>
          <button type="button" onClick={() => { onOrdenar(-1); setAbierto(false) }} style={popupItemStyle}>Z→A Ordenar de Z a A</button>
          <div style={{borderTop:'1px solid var(--gray-200)', margin:'6px 0'}} />
          <input placeholder="Buscar…" value={busqueda} onChange={e => setBusqueda(e.target.value)}
            style={{...inpFiltroStyle, width:'100%', marginBottom:6}} />
          <label style={{...popupItemStyle, display:'flex', alignItems:'center', gap:6, fontWeight:600}}>
            <input type="checkbox" checked={todosMarcados} onChange={toggleTodo} /> (Seleccionar todo)
          </label>
          <div style={{maxHeight:160, overflowY:'auto'}}>
            {visibles.map(v => (
              <label key={v} style={{...popupItemStyle, display:'flex', alignItems:'center', gap:6}}>
                <input type="checkbox" checked={seleccionados === null || seleccionados.has(v)} onChange={() => toggleValor(v)} />
                {v}
              </label>
            ))}
            {visibles.length === 0 && <div style={{fontSize:11, color:'var(--gray-500)', padding:'4px 2px'}}>Sin coincidencias</div>}
          </div>
        </div>
      )}
    </div>
  )
}
const inpFiltroStyle = { fontSize: 10.5, padding: '3px 5px', boxSizing: 'border-box', border:'1px solid var(--gray-300)', borderRadius:4 }
const popupItemStyle = { display:'block', width:'100%', textAlign:'left', background:'none', border:'none', cursor:'pointer', fontSize:12, padding:'3px 2px', borderRadius:3 }

// Ciclo de estados al hacer clic: VERDE → ROJO → F (falta) → L (licencia) → A (accidente del trabajo) → PS (permiso sin goce) → PC (permiso con goce) → VERDE
const CICLO = { VERDE: 'ROJO', ROJO: 'AUSENTE', AUSENTE: 'LICENCIA', LICENCIA: 'ACCIDENTE', ACCIDENTE: 'PERMISO', PERMISO: 'PERMISO_CG', PERMISO_CG: 'VERDE' }
const TICK = {
  VERDE:    { icon: '✔', color: '#16a34a', bg: '#dcfce7' },
  ROJO:     { icon: '✔', color: '#dc2626', bg: '#fee2e2' },
  AUSENTE:  { icon: 'F', color: '#dc2626', bg: '#fee2e2' },
  LICENCIA: { icon: 'L', color: '#2563eb', bg: '#dbeafe' },
  ACCIDENTE: { icon: 'A', color: '#ea580c', bg: '#ffedd5' },
  PERMISO:  { icon: 'PS', color: '#9333ea', bg: '#f3e8ff' },
  PERMISO_CG: { icon: 'PC', color: '#0d9488', bg: '#ccfbf1' },
}

// Nombres de mes abreviados en español
const MES_CORTO = ['ene','feb','mar','abr','may','jun','jul','ago','sep','oct','nov','dic']

function RegistroAsistencia({ periodo, centrosCosto, centroCostoId, setCentroCostoId,
  asistOpen, setAsistOpen, asistData, setAsistData, asistLoading, setAsistLoading, onRecalcular }) {

  const [localData, setLocalData] = useState(null)
  const [savedData, setSavedData] = useState(null)
  const [editMode, setEditMode]   = useState(false)
  const [guardando, setGuardando] = useState(false)
  const [guardadoOk, setGuardadoOk] = useState(false)
  const [asistError, setAsistError] = useState(null)

  const cargar = async (ccId) => {
    setAsistLoading(true); setEditMode(false); setAsistError(null)
    try {
      const r = await liquidacionesApi.getAsistencia(periodo, ccId || undefined)
      setAsistData(r.data)
      const copia = r.data.empleados.map(e => ({ ...e, asistencia: [...e.asistencia] }))
      setLocalData(copia); setSavedData(copia)
    } catch(e) {
      setAsistData(null); setLocalData(null)
      setAsistError(e?.response?.data?.detail || e?.message || 'Error al cargar asistencia')
    }
    finally { setAsistLoading(false) }
  }

  useEffect(() => {
    if (!asistOpen) return
    setLocalData(null); setSavedData(null)
    cargar(centroCostoId)
  }, [periodo, centroCostoId, asistOpen])

  const toggleCelda = (empIdx, diaIdx) => {
    if (!editMode || !localData) return
    setLocalData(prev => prev.map((e, i) => i === empIdx
      ? { ...e, asistencia: e.asistencia.map((s, j) => j === diaIdx ? CICLO[s] : s) }
      : e
    ))
  }

  const cancelar = () => {
    setLocalData(savedData.map(e => ({ ...e, asistencia: [...e.asistencia] })))
    setEditMode(false)
  }

  const desactivarDesdeAsistencia = async (emp) => {
    if (!confirm(`¿Eliminar/desactivar a ${emp.nombre}? Esto lo desactiva por completo en el sistema (no solo aquí): ya no aparecerá en NINGÚN centro de costo para generar liquidaciones. Puedes reactivarlo desde Trabajadores.`)) return
    try {
      await empleadosApi.delete(emp.id)
      setLocalData(prev => prev?.filter(e => e.id !== emp.id) || prev)
      setSavedData(prev => prev?.filter(e => e.id !== emp.id) || prev)
    } catch {
      alert('No se pudo desactivar al trabajador')
    }
  }

  const guardar = async () => {
    if (!localData) return
    setGuardando(true)
    const celdas = []
    localData.forEach(emp => {
      emp.asistencia.forEach((estado, i) => {
        const prev = savedData.find(e => e.id === emp.id)
        if (!prev || prev.asistencia[i] !== estado)
          celdas.push({ id_empleado: emp.id, dia: i + 1, estado })
      })
    })
    try {
      if (celdas.length) await liquidacionesApi.guardarAsistencia(periodo, celdas)
      setSavedData(localData.map(e => ({ ...e, asistencia: [...e.asistencia] })))
      setEditMode(false); setGuardadoOk(true)
    } catch { alert('Error al guardar') }
    finally { setGuardando(false) }
  }

  const [year, month] = periodo.split('-').map(Number)

  const hdrBtn = (label, onClick, danger) => (
    <button onClick={e => { e.stopPropagation(); onClick() }}
      style={{fontSize:11,padding:'3px 10px',borderRadius:4,border:'1px solid',cursor:'pointer',
        background: danger ? '#fee2e2' : '#fff', color: danger ? '#dc2626' : '#1e293b',
        borderColor: danger ? '#fca5a5' : '#94a3b8'}}>
      {label}
    </button>
  )

  return (
    <div style={{border:'1px solid #cbd5e1',borderRadius:'var(--radius)',marginBottom:16,overflow:'hidden',fontSize:12}}>
      <div style={{background:'#475569',color:'#fff',padding:'10px 16px',display:'flex',justifyContent:'space-between',alignItems:'center',cursor:'pointer',fontSize:13}}
        onClick={e => { if (['SELECT','BUTTON'].includes(e.target.tagName)) return; const next = !asistOpen; setAsistOpen(next); if (next && !localData) cargar(centroCostoId) }}>
        <div style={{display:'flex',alignItems:'center',gap:12,flexWrap:'wrap'}}>
          <strong style={{fontSize:13}}>📋 Registro de Asistencia</strong>
          <select value={centroCostoId} onClick={e => e.stopPropagation()}
            onChange={e => { e.stopPropagation(); setCentroCostoId(e.target.value) }}
            style={{fontSize:12,border:'1px solid #94a3b8',borderRadius:4,padding:'2px 8px',background:'#fff',color:'#1e293b',cursor:'pointer'}}>
            <option value="">— Todos los trabajadores —</option>
            {centrosCosto.map(c => <option key={c.id} value={c.id}>{c.nombre}</option>)}
          </select>
          {asistOpen && !editMode && hdrBtn('✏️ Editar', () => setEditMode(true))}
          {asistOpen && editMode && <>
            {hdrBtn(guardando ? 'Guardando…' : '💾 Guardar', guardar)}
            {hdrBtn('✖ Cancelar', cancelar, true)}
          </>}
          {guardadoOk && <>
            <span style={{fontSize:11,color:'#86efac'}}>✔ Guardado</span>
            <button onClick={e => { e.stopPropagation(); onRecalcular() }}
              style={{fontSize:11,padding:'3px 10px',borderRadius:4,border:'1px solid #86efac',cursor:'pointer',
                background:'#166534',color:'#dcfce7',fontWeight:600}}>
              🔄 Actualizar cálculo de liquidación
            </button>
          </>}
        </div>
        <span style={{fontSize:11,color:'#e2e8f0'}}>{asistOpen ? '▲' : '▼'}</span>
      </div>

      {asistOpen && (
        <div style={{background:'var(--bg)'}}>
          {editMode && <div style={{padding:'6px 12px',background:'#fefce8',borderBottom:'1px solid #fde68a',fontSize:11,color:'#92400e'}}>
            ✏️ Modo edición activo — haz clic en las celdas para cambiar el estado, luego guarda.
          </div>}
          <div style={{overflowX:'auto'}}>
            {asistLoading && <p style={{padding:16,color:'var(--gray-500)'}}>Cargando…</p>}
            {!asistLoading && asistError && <p style={{padding:16,color:'#b91c1c',fontWeight:500}}>⚠️ {asistError}</p>}
            {!asistLoading && !asistError && localData?.length === 0 && <p style={{padding:16,color:'var(--gray-500)'}}>No hay trabajadores para este filtro.</p>}
            {!asistLoading && localData?.length > 0 && asistData && (
              <table style={{borderCollapse:'collapse',minWidth:'100%',fontSize:11}}>
                <thead>
                  <tr>
                    <th style={{position:'sticky',left:0,zIndex:2,background:'#f8fafc',padding:'6px 12px',textAlign:'left',borderBottom:'1px solid #e2e8f0',minWidth:170,fontWeight:600,fontSize:12}}>Trabajador</th>
                    <th style={{padding:'6px 4px',textAlign:'center',borderBottom:'1px solid #e2e8f0',background:'#f8fafc',minWidth:28}}></th>
                    {Array.from({length: asistData.dias}, (_,i) => {
                      const d = new Date(year, month-1, i+1)
                      const inhabil = asistData.tipo_dia[i] === 'INHABIL'
                      return <th key={i} style={{padding:'4px 3px',textAlign:'center',minWidth:32,
                        background: inhabil ? '#fef2f2' : '#f8fafc',borderBottom:'1px solid #e2e8f0',
                        borderLeft: d.getDay()===1 ? '2px solid #cbd5e1' : '1px solid #f1f5f9',
                        color: inhabil ? '#dc2626' : '#475569',fontWeight:600}}>
                        <div>{String(i+1).padStart(2,'0')}</div>
                        <div style={{fontSize:9,fontWeight:400}}>{['dom','lun','mar','mié','jue','vie','sáb'][d.getDay()]}</div>
                      </th>
                    })}
                  </tr>
                </thead>
                <tbody>
                  {localData.map((emp, empIdx) => (
                    <tr key={emp.id} style={{borderBottom:'1px solid #f1f5f9'}}>
                      <td style={{position:'sticky',left:0,zIndex:1,background:'var(--bg)',padding:'4px 12px',fontWeight:500,whiteSpace:'nowrap',borderRight:'1px solid #e2e8f0'}}>{emp.nombre}</td>
                      <td style={{textAlign:'center',padding:'2px'}}>
                        <button onClick={() => desactivarDesdeAsistencia(emp)} title="Eliminar/desactivar trabajador"
                          style={{width:18,height:18,borderRadius:'50%',border:'1px solid #fca5a5',background:'#fee2e2',
                            color:'#dc2626',fontSize:11,lineHeight:1,cursor:'pointer',display:'inline-flex',
                            alignItems:'center',justifyContent:'center',padding:0}}>✕</button>
                      </td>
                      {emp.asistencia.map((estado, diaIdx) => {
                        const s = TICK[estado] || TICK.VERDE
                        const changed = savedData && savedData[empIdx]?.asistencia[diaIdx] !== estado
                        return <td key={diaIdx} onClick={() => toggleCelda(empIdx, diaIdx)}
                          style={{textAlign:'center',cursor: editMode ? 'pointer' : 'default',padding:'3px 2px',
                            borderLeft:'1px solid #f1f5f9',
                            background: asistData.tipo_dia[diaIdx]==='INHABIL' ? '#fff8f8' : 'transparent'}}>
                          <span style={{display:'inline-flex',alignItems:'center',justifyContent:'center',
                            width:22,height:22,borderRadius:4,background:s.bg,color:s.color,fontSize:s.icon.length > 1 ? 9 : 12,fontWeight:700,
                            border:`${changed?2:1}px solid ${changed?s.color:s.color+'40'}`
                          }}>{s.icon}</span>
                        </td>
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
          <div style={{display:'flex',gap:16,padding:'8px 12px',fontSize:11,color:'var(--gray-500)',borderTop:'1px solid #f1f5f9'}}>
            <span><span style={{color:'#16a34a',fontWeight:700}}>✔</span> Presente hábil</span>
            <span><span style={{color:'#dc2626',fontWeight:700}}>✔</span> Presente feriado/fin de semana</span>
            <span><span style={{color:'#dc2626',fontWeight:700}}>F</span> Falta</span>
            <span><span style={{color:'#2563eb',fontWeight:700}}>L</span> Licencia médica</span>
            <span><span style={{color:'#ea580c',fontWeight:700}}>A</span> Accidente del trabajo</span>
            <span><span style={{color:'#9333ea',fontWeight:700}}>PS</span> Permiso sin goce</span>
            <span><span style={{color:'#0d9488',fontWeight:700}}>PC</span> Permiso con goce</span>
          </div>
        </div>
      )}
    </div>
  )
}

export default function Liquidaciones() {
  const { empresaActual } = useEmpresa()
  const { usuario } = useAuth()
  const [recalculandoAportes, setRecalculandoAportes] = useState(false)
  const [msgRecalculo, setMsgRecalculo] = useState('')

  const recalcularAportesPatronales = async () => {
    if (!confirm(`¿Recalcular los aportes patronales (SIS, Seguro Social, Rentabilidad Protegida) de todas las liquidaciones del período ${periodo}? No se modificará el sueldo ni el líquido a pagar del trabajador.`)) return
    setRecalculandoAportes(true); setMsgRecalculo('')
    try {
      const r = await liquidacionesApi.recalcularAportesPatronales(periodo)
      setMsgRecalculo(`✅ ${r.data.total_actualizadas} liquidación(es) actualizadas`)
    } catch (e) {
      setMsgRecalculo(`❌ ${e.response?.data?.detail || 'Error al recalcular'}`)
    } finally { setRecalculandoAportes(false) }
  }
  const [tab, setTab]         = useState('lista')        // 'lista' | 'calcular'
  const [periodo, setPeriodo] = useState(PERIODO_DEFAULT)
  const [lista, setLista]     = useState([])
  const [loading, setLoading] = useState(false)
  const [empleados, setEmpleados] = useState([])
  const periodoIndicadores = periodo
  const [indicadores, setIndicadores] = useState(null)
  const [verifUfUtm, setVerifUfUtm] = useState({ uf: true, utm: true })
  const [fuenteIndicadores, setFuenteIndicadores] = useState(null)
  const [afpData, setAfpData] = useState([])
  const [afcData, setAfcData] = useState([])
  const [tramosIU, setTramosIU] = useState([])
  const [indicOpen, setIndicOpen] = useState(false)
  const [refrescando, setRefrescando] = useState(false)

  // Registro de Asistencia
  const [asistOpen, setAsistOpen] = useState(false)
  const [centrosCosto, setCentrosCosto] = useState([])
  const [centroCostoId, setCentroCostoId] = useState('')
  const [asistData, setAsistData] = useState(null)   // { dias, tipo_dia, empleados }
  const [asistLoading, setAsistLoading] = useState(false)
  const pendingRef = useRef({})
  const [periodoCerrado, setPeriodoCerrado] = useState(false)
  const [cambiandoCierre, setCambiandoCierre] = useState(false)

  // Licencias del período (para declarar manualmente en Previred)
  const [licenciasOpen, setLicenciasOpen] = useState(false)
  const [licenciasData, setLicenciasData] = useState(null)
  const [licenciasLoading, setLicenciasLoading] = useState(false)
  const verLicencias = async () => {
    setLicenciasOpen(true); setLicenciasLoading(true)
    try {
      const r = await liquidacionesApi.licencias(periodo, empresaActual?.id)
      setLicenciasData(r.data)
    } catch { setLicenciasData({ periodo, trabajadores: [], error: true }) }
    finally { setLicenciasLoading(false) }
  }

  // Asientos contables de remuneraciones
  const [estadoContable, setEstadoContable] = useState(null)
  const [generandoAsiento, setGenerandoAsiento] = useState(false)

  const [msg, setMsg] = useState('')

  // Filtros tipo Excel de la tabla "lista": null = todos seleccionados (sin filtro)
  const [selCC, setSelCC]               = useState(null)
  const [selTrabajador, setSelTrabajador] = useState(null)
  const [selEstado, setSelEstado]       = useState(null)
  const [ordenLiq, setOrdenLiq]         = useState({ key: null, dir: 1 })

  // Resumen tab
  const [resumen, setResumen]         = useState(null)
  const [resumenLoading, setResumenLoading] = useState(false)

  useEffect(() => {
    if (tab !== 'resumen') return
    setResumenLoading(true)
    liquidacionesApi.resumenDescuentos(periodo)
      .then(r => setResumen(r.data))
      .catch(() => setResumen({ por_trabajador: [], por_institucion: [] }))
      .finally(() => setResumenLoading(false))
  }, [tab, periodo])

  // Calcular tab
  const [calcData, setCalcData]     = useState(null)
  const [calcLoading, setCalcLoading] = useState(false)
  const [empleadoForms, setEmpleadoForms] = useState({})
  const [calcPreviews, setCalcPreviews]   = useState({})
  const [calcMsg, setCalcMsg]       = useState('')
  const [emitiendo, setEmitiendo]   = useState({})

  useEffect(() => {
    empleadosApi.list({ activo: true, limit: 200 }).then(r => setEmpleados(r.data)).catch(() => {})
    catalogosApi.centrosCosto().then(r => setCentrosCosto(r.data || [])).catch(() => {})
  }, [])

  useEffect(() => {
    if (tab !== 'lista') return
    setLoading(true)
    liquidacionesApi.listarPeriodo(periodo)
      .then(r => setLista(r.data))
      .catch(() => setLista([]))
      .finally(() => setLoading(false))
  }, [periodo, tab])

  useEffect(() => {
    liquidacionesApi.indicadores(periodoIndicadores)
      .then(r => {
        setIndicadores(r.data.indicadores)
        setFuenteIndicadores(r.data.fuente)
        setVerifUfUtm({ uf: r.data.uf_verificada !== false, utm: r.data.utm_verificada !== false })
        setAfpData(r.data.afp || [])
        setAfcData(r.data.afc || [])
        setTramosIU(r.data.tramos_impuesto_unico || [])
      })
      .catch(() => { setIndicadores(null); setFuenteIndicadores(null) })
  }, [periodoIndicadores])

  useEffect(() => {
    liquidacionesApi.indicadores(periodo)
      .then(r => setPeriodoCerrado(!!r.data.cerrado))
      .catch(() => setPeriodoCerrado(false))
  }, [periodo])

  const cargarEstadoContable = () => {
    if (!empresaActual) return
    remuneracionesContabilidadApi.estadoPeriodo(empresaActual.id, periodo)
      .then(r => setEstadoContable(r.data))
      .catch(() => setEstadoContable(null))
  }
  useEffect(cargarEstadoContable, [empresaActual, periodo])

  async function generarAsientoProvision() {
    setGenerandoAsiento(true); setMsg('')
    try {
      await remuneracionesContabilidadApi.generarProvision(empresaActual.id, periodo)
      setMsg('✅ Asiento de provisión generado')
      cargarEstadoContable()
    } catch (e) {
      setMsg(e.response?.data?.detail || 'Error generando el asiento de provisión')
    } finally { setGenerandoAsiento(false) }
  }

  async function generarAsientoPago() {
    setGenerandoAsiento(true); setMsg('')
    try {
      await remuneracionesContabilidadApi.generarPago(empresaActual.id, periodo)
      setMsg('✅ Asiento de pago generado')
      cargarEstadoContable()
    } catch (e) {
      setMsg(e.response?.data?.detail || 'Error generando el asiento de pago')
    } finally { setGenerandoAsiento(false) }
  }

  const toggleCierre = async () => {
    setCambiandoCierre(true); setMsg('')
    try {
      if (periodoCerrado) {
        await liquidacionesApi.reabrirPeriodo(periodo)
        setPeriodoCerrado(false)
      } else {
        await liquidacionesApi.cerrarPeriodo(periodo)
        setPeriodoCerrado(true)
      }
    } catch (e) {
      setMsg(e.response?.data?.detail || 'Error al cambiar el estado del período')
    } finally { setCambiandoCierre(false) }
  }

  const cargarCalcData = async (ccOverride) => {
    const cc = ccOverride ?? centroCostoId
    if (!cc) return
    setCalcLoading(true); setCalcMsg(''); setCalcData(null); setCalcPreviews({})
    try {
      const [asistRes, listaRes] = await Promise.all([
        liquidacionesApi.getAsistencia(periodo, cc),
        liquidacionesApi.listarPeriodo(periodo),
      ])
      const yaEmitidos = new Set((listaRes.data || []).map(l => l.id_empleado))
      setCalcData(asistRes.data)
      const forms = {}
      asistRes.data.empleados.forEach(emp => {
        // Licencia médica se excluye de días trabajados igual que Ausente:
        // esos días no los paga el empleador, va por subsidio/Isapre, así
        // que no deben formar parte del imponible base para AFP/AFC/etc.
        const ausenteCount = emp.asistencia.filter(s => ['AUSENTE', 'LICENCIA', 'ACCIDENTE', 'PERMISO'].includes(s)).length
        const dias = 30 - ausenteCount
        forms[emp.id] = {
          expanded: false,
          emitido: yaEmitidos.has(emp.id),
          dias_trabajados: dias,
          colacion_base: emp.colacion || 0,
          movilizacion_base: emp.movilizacion || 0,
          viaticos_base: 200000,
          colacion:     Math.round((emp.colacion    || 0) / 30 * dias),
          movilizacion: Math.round((emp.movilizacion|| 0) / 30 * dias),
          viaticos:     Math.round(200000 / 30 * dias),
          he_days: {},
          aguinaldo: 0, anticipo: 0, prestamo: 0, observacion: '',
          bono_imponible: 0, bono_imponible_glosa: '',
          bono_no_imponible: 0, bono_no_imponible_glosa: '',
        }
      })
      // Auto-expandir el primer empleado pendiente
      const primero = asistRes.data.empleados.find(e => !forms[e.id].emitido)
      if (primero) forms[primero.id].expanded = true
      setEmpleadoForms(forms)
    } catch { setCalcMsg('Error al cargar empleados del CC') }
    finally { setCalcLoading(false) }
  }

  const [rutCopiado, setRutCopiado] = useState(null)
  const copiarRut = async (rut) => {
    if (!rut) return
    try {
      await navigator.clipboard.writeText(rut)
      setRutCopiado(rut)
      setTimeout(() => setRutCopiado(r => r === rut ? null : r), 1500)
    } catch {
      alert('No se pudo copiar el RUT')
    }
  }

  const marcarPagada = async (l) => {
    const nombre = l.nombre_empleado || `Trabajador #${l.id_empleado}`
    if (!confirm(`¿Marcar como PAGADA la liquidación de ${nombre} (${l.periodo})?`)) return
    try {
      await liquidacionesApi.marcarPagada(l.id)
      setLista(prev => prev.map(x => x.id === l.id ? { ...x, estado: 'PAGADA' } : x))
    } catch (e) {
      alert(e.response?.data?.detail || 'No se pudo marcar como pagada')
    }
  }

  const recalcularLiquidacion = async (l) => {
    const nombre = l.nombre_empleado || `Trabajador #${l.id_empleado}`
    if (!confirm(`¿Recalcular la liquidación de ${nombre} (${l.periodo}) con la UF/indicadores, el contrato y el Registro de Asistencia actuales? Se mantienen horas extra, bonos y anticipos ingresados.`)) return
    try {
      const r = await liquidacionesApi.recalcular(l.id)
      const { nombre_empleado, rut_empleado, cc_codigo, cc_nombre, ...datos } = r.data
      setLista(prev => prev.map(x => x.id === l.id ? { ...x, ...datos } : x))
    } catch (e) {
      alert(e.response?.data?.detail || 'No se pudo recalcular la liquidación')
    }
  }

  const eliminarLiquidacion = async (l) => {
    const nombre = l.nombre_empleado || `Trabajador #${l.id_empleado}`
    if (!confirm(`¿Eliminar la liquidación de ${nombre} (${l.periodo})? Esta acción no se puede deshacer.`)) return
    try {
      await liquidacionesApi.eliminar(l.id)
      setLista(prev => prev.filter(x => x.id !== l.id))
    } catch (e) {
      alert(e.response?.data?.detail || 'No se pudo eliminar la liquidación')
    }
  }

  const desactivarTrabajador = async (emp) => {
    if (!confirm(`¿Desactivar a ${emp.nombre}? Esto lo desactiva por completo en el sistema (no solo en este CC): ya no aparecerá en NINGÚN centro de costo para generar liquidaciones. Puedes reactivarlo desde Trabajadores.`)) return
    try {
      await empleadosApi.delete(emp.id)
      setCalcData(cd => cd && ({...cd, empleados: cd.empleados.filter(e => e.id !== emp.id)}))
      setCalcMsg(`✅ ${emp.nombre} desactivado`)
      setTimeout(() => setCalcMsg(m => m.startsWith('✅') ? '' : m), 3000)
    } catch {
      alert('No se pudo desactivar al trabajador')
    }
  }

  const setEF = (empId, patch) =>
    setEmpleadoForms(f => ({...f, [empId]: {...f[empId], ...patch}}))

  const setHeDia = (empId, dia, patch) =>
    setEmpleadoForms(f => {
      const ef = f[empId]
      return {...f, [empId]: {...ef, he_days: {...ef.he_days, [dia]: {...(ef.he_days[dia]||{h50:0,h100:0}), ...patch}}}}
    })

  const valorHH = (emp) => {
    // Base = max(sueldo_base_contrato, sueldo_mínimo)
    const base = Math.max(emp?.sueldo_base || 0, indicadores?.sueldo_minimo || 0)
    const hs = emp?.horas_semanales || 42
    // Factor = 1/30 * 28/(hs*4), redondeado 6 decimales
    const factor = Math.round((1/30 * 28/(hs * 4)) * 1e6) / 1e6
    return base * factor
  }

  const heClp = (empId, ef) => {
    const emp = calcData?.empleados.find(e => e.id === empId)
    const vh = valorHH(emp)
    const he50  = Object.values(ef.he_days).reduce((s,d) => s + Math.round((Number(d.h50 )||0) * vh * 1.5), 0)
    const he100 = Object.values(ef.he_days).reduce((s,d) => s + Math.round((Number(d.h100)||0) * vh * 2.0), 0)
    return { he50, he100 }
  }

  const calcularEmp = async (empId) => {
    const ef = empleadoForms[empId]; if (!ef) return
    const { he50: totalHe50, he100: totalHe100 } = heClp(empId, ef)
    setCalcMsg('')
    try {
      const r = await liquidacionesApi.calcular({
        periodo, id_empleado: empId,
        dias_trabajados: ef.dias_trabajados,
        horas_extra_50: totalHe50,
        horas_extra_100: totalHe100,
        aguinaldo: ef.aguinaldo,
        bono_imponible: ef.bono_imponible,
        bono_imponible_glosa: ef.bono_imponible_glosa || undefined,
        colacion: ef.colacion,
        movilizacion: ef.movilizacion,
        viaticos: ef.viaticos,
        bono_no_imponible: ef.bono_no_imponible,
        bono_no_imponible_glosa: ef.bono_no_imponible_glosa || undefined,
        anticipo: ef.anticipo,
        prestamo: ef.prestamo,
        observacion: ef.observacion,
      })
      setCalcPreviews(p => ({...p, [empId]: r.data}))
    } catch(e) { setCalcMsg(e.response?.data?.detail || 'Error al calcular') }
  }

  const emitirEmp = async (empId) => {
    const ef = empleadoForms[empId]; if (!ef) return
    const { he50: totalHe50, he100: totalHe100 } = heClp(empId, ef)
    setEmitiendo(e => ({...e, [empId]: true})); setCalcMsg('')
    try {
      const res = await liquidacionesApi.emitir({
        periodo, id_empleado: empId,
        dias_trabajados: ef.dias_trabajados,
        horas_extra_50: totalHe50,
        horas_extra_100: totalHe100,
        aguinaldo: ef.aguinaldo,
        bono_imponible: ef.bono_imponible,
        bono_imponible_glosa: ef.bono_imponible_glosa || undefined,
        colacion: ef.colacion,
        movilizacion: ef.movilizacion,
        viaticos: ef.viaticos,
        bono_no_imponible: ef.bono_no_imponible,
        bono_no_imponible_glosa: ef.bono_no_imponible_glosa || undefined,
        anticipo: ef.anticipo,
        prestamo: ef.prestamo,
        observacion: ef.observacion,
        id_centro_costo: centroCostoId ? Number(centroCostoId) : undefined,
      })
      const liqId = res.data.id
      setCalcPreviews(p => ({...p, [empId]: null}))
      // Marcar como emitido (guardando el id), expandir el siguiente pendiente
      setEmpleadoForms(f => {
        const updated = {...f, [empId]: {...f[empId], expanded: false, emitido: true, liqId}}
        const empleados = calcData?.empleados || []
        const idxActual = empleados.findIndex(e => e.id === empId)
        const siguiente = empleados.slice(idxActual + 1).find(e => !updated[e.id]?.emitido)
        if (siguiente) {
          updated[siguiente.id] = {...updated[siguiente.id], expanded: true}
        } else {
          // Todos emitidos → volver a lista tras 1.5s
          setTimeout(() => setTab('lista'), 1500)
        }
        return updated
      })
      // Toast auto-dismiss
      const nombre = calcData.empleados.find(e => e.id === empId)?.nombre
      setCalcMsg(`✅ Liquidación de ${nombre} emitida`)
      setTimeout(() => setCalcMsg(m => m.startsWith('✅') ? '' : m), 3000)
    } catch(e) { setCalcMsg(e.response?.data?.detail || 'Error al emitir') }
    finally { setEmitiendo(e => ({...e, [empId]: false})) }
  }

  const descargar = async (fn, nombreDefault) => {
    try {
      const r = await fn()
      const disposition = r.headers['content-disposition'] || ''
      const match = disposition.match(/filename="?([^"]+)"?/)
      const nombre = match ? match[1] : nombreDefault
      const url = URL.createObjectURL(new Blob([r.data]))
      const a = document.createElement('a')
      a.href = url; a.download = nombre
      document.body.appendChild(a); a.click(); a.remove()
      URL.revokeObjectURL(url)
    } catch (e) {
      setMsg(e.response?.status === 404
        ? `No hay liquidaciones EMITIDAS para ${periodo}`
        : 'Error al generar el archivo')
    }
  }

  const calcular = async () => {
    if (!form.id_empleado) return setMsg('Selecciona un empleado')
    setMsg(''); setPreview(null)
    try {
      const r = await liquidacionesApi.calcular({ ...form, periodo,
        id_empleado: parseInt(form.id_empleado) })
      setPreview(r.data)
    } catch(e) {
      setMsg(e.response?.data?.detail || 'Error al calcular')
    }
  }

  const emitir = async () => {
    if (!preview) return
    setEmitiendo(true); setMsg('')
    try {
      await liquidacionesApi.emitir({ ...form, periodo,
        id_empleado: parseInt(form.id_empleado) })
      setMsg('✅ Liquidación emitida correctamente')
      setPreview(null)
      setTab('lista')
    } catch(e) {
      setMsg(e.response?.data?.detail || 'Error al emitir')
    } finally { setEmitiendo(false) }
  }

  const valorLiq = (l, key) => ({
    cc: l.cc_codigo || '(Sin CC)',
    trabajador: l.nombre_empleado || `Trabajador #${l.id_empleado}`,
    periodo: l.periodo,
    estado: l.estado,
  }[key])

  const opcionesCC         = useMemo(() => [...new Set(lista.map(l => valorLiq(l, 'cc')))].sort(), [lista])
  const opcionesTrabajador = useMemo(() => [...new Set(lista.map(l => valorLiq(l, 'trabajador')))].sort(), [lista])
  const opcionesEstado     = useMemo(() => [...new Set(lista.map(l => valorLiq(l, 'estado')))].sort(), [lista])

  const listaFiltrada = useMemo(() => {
    let r = lista.filter(l =>
      (selCC === null || selCC.has(valorLiq(l, 'cc'))) &&
      (selTrabajador === null || selTrabajador.has(valorLiq(l, 'trabajador'))) &&
      (selEstado === null || selEstado.has(valorLiq(l, 'estado')))
    )
    if (ordenLiq.key) {
      r = [...r].sort((a, b) => String(valorLiq(a, ordenLiq.key)).localeCompare(String(valorLiq(b, ordenLiq.key))) * ordenLiq.dir)
    }
    return r
  }, [lista, selCC, selTrabajador, selEstado, ordenLiq])

  return (
    <div>
      <div className="page-header">
        <h1>Liquidaciones de Sueldo</h1>
        <div className="flex gap-2">
          <select className="select" style={{width:'auto'}} value={periodo}
            onChange={e => setPeriodo(e.target.value)}>
            {PERIODOS.map(p => <option key={p} value={p}>{p}</option>)}
          </select>
          <button className={`btn ${tab==='lista'?'btn-primary':'btn-outline'}`}
            onClick={() => setTab('lista')}>📋 Lista</button>
          <button className={`btn ${tab==='calcular'?'btn-primary':'btn-outline'}`}
            onClick={() => { setTab('calcular'); if (centroCostoId && !calcData) cargarCalcData(centroCostoId) }}>➕ Nueva</button>
          <button className={`btn ${tab==='resumen'?'btn-primary':'btn-outline'}`}
            onClick={() => setTab('resumen')}>📊 Resumen</button>
          <button className="btn btn-outline"
            onClick={() => descargar(() => liquidacionesApi.exportarPrevired(periodo), `previred_${periodo}.csv`)}>
            ⬇️ Archivo Previred
          </button>
          <button className="btn btn-outline" onClick={verLicencias}>
            🩺 Licencias del período
          </button>
          <button className="btn btn-outline"
            onClick={() => descargar(() => liquidacionesApi.exportarLibroRemuneraciones(periodo), `libro_remuneraciones_${periodo}.csv`)}>
            ⬇️ Libro Remuneraciones DT
          </button>
          {centroCostoId && (
            <button className="btn btn-outline"
              onClick={() => descargar(() => liquidacionesApi.descargarWordCC(periodo, centroCostoId), `liquidaciones_${periodo}_CC${centroCostoId}.docx`)}>
              ⬇️ Word del CC
            </button>
          )}
          <button className={`btn ${periodoCerrado ? 'btn-outline' : 'btn-danger'}`}
            onClick={toggleCierre} disabled={cambiandoCierre}>
            {cambiandoCierre ? '…' : periodoCerrado ? '🔓 Reabrir Período' : '🔒 Cerrar Período'}
          </button>
        </div>
      </div>
      {periodoCerrado && (
        <p style={{fontSize:12,color:'var(--danger)',marginTop:-8,marginBottom:16}}>
          Este período está cerrado: no se pueden emitir ni pagar liquidaciones para {periodo}.
        </p>
      )}
      {msg && <p style={{fontSize:12,marginTop:-8,marginBottom:16, color: msg.startsWith('✅') ? 'var(--success, green)' : 'var(--danger)'}}>{msg}</p>}

      {estadoContable && (
        <div style={{display:'flex', gap:12, alignItems:'center', flexWrap:'wrap', background:'var(--gray-50, #fafafa)', border:'1px solid var(--gray-200, #e0e0e0)', borderRadius:8, padding:'10px 14px', marginBottom:16, fontSize:12}}>
          <strong>Contabilidad:</strong>
          <span>{estadoContable.n_liquidaciones} liquidaciones ({estadoContable.n_pagadas} pagadas)</span>
          <button className="btn btn-outline btn-sm" disabled={generandoAsiento || !!estadoContable.id_asiento_provision}
            onClick={generarAsientoProvision}>
            {estadoContable.id_asiento_provision ? `✓ Asiento Provisión N° ${estadoContable.id_asiento_provision}` : 'Generar Asiento Provisión'}
          </button>
          <button className="btn btn-outline btn-sm" disabled={generandoAsiento || !estadoContable.id_asiento_provision || !!estadoContable.id_asiento_pago}
            onClick={generarAsientoPago}>
            {estadoContable.id_asiento_pago ? `✓ Asiento Pago N° ${estadoContable.id_asiento_pago} (Bco. Santander)` : 'Generar Asiento Pago (Bco. Santander)'}
          </button>
          <Link to="/config-asientos-remuneraciones" style={{fontSize:11}}>Configurar cuentas</Link>
        </div>
      )}

      <p style={{fontSize:12,color:'var(--gray-500)',marginTop:-8,marginBottom:16}}>
        Estos archivos se generan a partir de las liquidaciones EMITIDAS del período. Súbelos manualmente en
        previred.com y en el portal Mi DT — la app no inicia sesión por ti.
      </p>

      {/* ── Indicadores Previsionales (colapsable) ── */}
      {indicadores && (() => {
        const clp = n => `$${Number(n||0).toLocaleString('es-CL')}`
        const pct = (n,d=2) => `${((n||0)*100).toFixed(d)}%`
        const th = txt => <th style={{textAlign:'right',color:'var(--gray-500)',fontWeight:500,paddingBottom:6,fontSize:11}}>{txt}</th>
        const thL = txt => <th style={{textAlign:'left',color:'var(--gray-500)',fontWeight:500,paddingBottom:6,fontSize:11}}>{txt}</th>
        const td = (v,bold) => <td style={{textAlign:'right',fontWeight:bold?600:400,paddingTop:3}}>{v}</td>
        const tdL = (v,bold) => <td style={{paddingTop:3,fontWeight:bold?600:400}}>{v}</td>
        const headerRowStyle = {display:'flex',gap:20,alignItems:'center',flexWrap:'wrap',padding:'8px 16px',background:'#f8fafc',fontSize:13}
        const Chip = ({label, value}) => (
          <span style={{color:'var(--gray-600)'}}>{label} <strong style={{color:'var(--text)'}}>{value}</strong></span>
        )
        return (
          <div style={{border:'1px solid #cbd5e1',borderRadius:'var(--radius)',marginBottom:16,overflow:'hidden',fontSize:13}}>

            {/* Fila 1: título + selector + UF UTM UTA Sueldo Mín Tope Gratif SIS + fuente + toggle */}
            <div style={{...headerRowStyle,cursor:'pointer',justifyContent:'space-between'}}
              onClick={e => { if (e.target.tagName !== 'SELECT') setIndicOpen(o => !o) }}>
              <div style={{display:'flex',gap:20,alignItems:'center',flexWrap:'wrap'}}>
                <div style={{display:'flex',alignItems:'center',gap:8}}>
                  <strong style={{fontSize:13}}>📊 Indicadores Previsionales</strong>
                  <span style={{fontSize:13,color:'var(--gray-500)',padding:'2px 6px'}}>{periodoIndicadores}</span>
                  <button title="Actualizar desde Gael Cloud" disabled={refrescando}
                    onClick={async e => { e.stopPropagation(); setRefrescando(true); try { const r = await liquidacionesApi.refrescarIndicadores(periodoIndicadores); setIndicadores(r.data.indicadores); setFuenteIndicadores(r.data.fuente); setVerifUfUtm({ uf: r.data.uf_verificada !== false, utm: r.data.utm_verificada !== false }); setAfpData(r.data.afp||[]); setAfcData(r.data.afc||[]); setTramosIU(r.data.tramos_impuesto_unico||[]) } catch{} finally { setRefrescando(false) } }}
                    style={{fontSize:12,border:'1px solid #cbd5e1',borderRadius:4,padding:'2px 8px',background:'var(--bg)',cursor:'pointer',color:'var(--primary)'}}>
                    {refrescando ? '…' : '🔄'}
                  </button>
                </div>
                <Chip label="UF" value={`$${Number(indicadores.uf||0).toLocaleString('es-CL',{minimumFractionDigits:2})}`} />
                <Chip label="UTM" value={clp(indicadores.utm)} />
                <Chip label="UTA" value={clp(indicadores.uta)} />
                <Chip label="Sueldo Mín." value={clp(indicadores.sueldo_minimo)} />
                <Chip label="Tope Gratif." value={clp(indicadores.tope_gratif)} />
                <Chip label="SIS" value={pct(indicadores.sis)} />
              </div>
              <span style={{fontSize:11,color:'var(--gray-500)',whiteSpace:'nowrap',marginLeft:12}}>
                {fuenteIndicadores === 'API_GATEWAY' ? '🟢 Gael Cloud' : fuenteIndicadores === 'MANUAL' ? '🔵 Manual' : '🟡 Respaldo'}
                {' '}{indicOpen ? '▲' : '▼'}
              </span>
            </div>

            {/* Fila 2: topes y aportes — siempre visible, mismo estilo */}
            <div style={{...headerRowStyle,borderTop:'1px solid #bfdbfe',cursor:'pointer'}}
              onClick={() => setIndicOpen(o => !o)}>
              <Chip label="Tope Imponible AFP (90 UF)" value={clp(indicadores.renta_tope_afp)} />
              <Chip label="Tope Imponible AFC (135.2 UF)" value={clp(indicadores.renta_tope_afc)} />
              <Chip label="Aporte Empleador AFP" value={pct(indicadores.aporte_empleador_afp)} />
              <Chip label="Seguro Social" value={pct(indicadores.seguro_social,1)} />
              <Chip label="Rentabilidad Protegida" value={pct(indicadores.rentabilidad_protegida,1)} />
            </div>

            {(!verifUfUtm.uf || !verifUfUtm.utm) && (
              <div style={{padding:'8px 12px',borderTop:'1px solid #fecaca',background:'#fef2f2',color:'#b91c1c',fontSize:12,fontWeight:600}}>
                ⚠️ No existe {!verifUfUtm.uf ? 'la UF del último día del mes' : ''}{!verifUfUtm.uf && !verifUfUtm.utm ? ' ni ' : ''}{!verifUfUtm.utm ? `la UTM de ${periodo}` : ''} para el cálculo: no se pueden calcular ni emitir liquidaciones de este período hasta obtenerla o ingresarla a mano.
              </div>
            )}
            {usuario?.rol === 'SUPERADMIN' && (
              <div style={{padding:'8px 12px',borderTop:'1px solid #bfdbfe',display:'flex',alignItems:'center',gap:10}}>
                <button onClick={e => { e.stopPropagation(); recalcularAportesPatronales() }} disabled={recalculandoAportes}
                  style={{fontSize:12,border:'1px solid #cbd5e1',borderRadius:4,padding:'4px 10px',background:'var(--bg)',cursor:'pointer',color:'var(--primary)'}}>
                  {recalculandoAportes ? 'Recalculando…' : `🔄 Recalcular aportes patronales de ${periodo}`}
                </button>
                {msgRecalculo && <span style={{fontSize:12}}>{msgRecalculo}</span>}
                <button onClick={async e => {
                    e.stopPropagation()
                    const txt = prompt(`UF del período ${periodo} (ej. 41439,89). Actual: ${indicadores?.uf ?? '—'}`)
                    if (!txt) return
                    const v = Number(String(txt).replace(/\./g, '').replace(',', '.'))
                    if (!(v > 0)) { alert('Valor de UF inválido'); return }
                    try {
                      const r = await liquidacionesApi.corregirUf(periodo, v)
                      setIndicadores(ind => ({ ...ind, uf: r.data.uf })); setFuenteIndicadores(r.data.fuente); setVerifUfUtm(v => ({ ...v, uf: true }))
                      alert(`UF de ${periodo} corregida a ${r.data.uf}. Las liquidaciones ya emitidas de este período deben eliminarse y emitirse de nuevo para tomar la UF corregida.`)
                    } catch (err) { alert(err.response?.data?.detail || 'No se pudo corregir la UF') }
                  }}
                  style={{fontSize:12,border:'1px solid #cbd5e1',borderRadius:4,padding:'4px 10px',background:'var(--bg)',cursor:'pointer',color:'var(--primary)'}}>
                  ✏️ Corregir UF de {periodo}
                </button>
                <button onClick={async e => {
                    e.stopPropagation()
                    const txt = prompt(`UTM de ${periodo} (ej. 70588). Actual: ${indicadores?.utm ?? '—'}`)
                    if (!txt) return
                    const v = Number(String(txt).replace(/\./g, '').replace(',', '.'))
                    if (!(v > 0)) { alert('Valor de UTM inválido'); return }
                    try {
                      const r = await liquidacionesApi.corregirUtm(periodo, v)
                      setIndicadores(ind => ({ ...ind, utm: r.data.utm })); setFuenteIndicadores(r.data.fuente); setVerifUfUtm(x => ({ ...x, utm: true }))
                      alert(`UTM de ${periodo} corregida a ${r.data.utm}.`)
                    } catch (err) { alert(err.response?.data?.detail || 'No se pudo corregir la UTM') }
                  }}
                  style={{fontSize:12,border:'1px solid #cbd5e1',borderRadius:4,padding:'4px 10px',background:'var(--bg)',cursor:'pointer',color:'var(--primary)'}}>
                  ✏️ Corregir UTM de {periodo}
                </button>
              </div>
            )}

            {/* Contenido expandido: solo AFP, AFC, Tramos IU */}
            {indicOpen && (() => {
              const tblHeader = (title, cols) => (
                <thead>
                  <tr><th colSpan={cols} style={{background:'var(--primary)',color:'#fff',textAlign:'center',fontWeight:700,fontSize:12,padding:'7px 10px',letterSpacing:'0.05em'}}>{title}</th></tr>
                  <tr style={{background:'#f8fafc'}}>
                    {/* columnas inyectadas por cada tabla */}
                  </tr>
                </thead>
              )
              const tblStyle = {width:'100%',fontSize:12,borderCollapse:'collapse',border:'1px solid #cbd5e1',borderRadius:6,overflow:'hidden'}
              const thS = (txt, right) => <th style={{padding:'5px 10px',textAlign:right?'right':'left',color:'var(--gray-600)',fontWeight:600,fontSize:11,background:'#f8fafc',borderBottom:'1px solid #cbd5e1'}}>{txt}</th>
              const tdS = (v, right, bold) => <td style={{padding:'5px 10px',textAlign:right?'right':'left',fontWeight:bold?600:400,borderTop:'1px solid #e0e7ff'}}>{v}</td>
              const TableTitle = ({title}) => (
                <tr><td colSpan={99} style={{background:'#475569',color:'#fff',textAlign:'center',fontWeight:700,fontSize:12,padding:'7px 10px',letterSpacing:'0.05em',textTransform:'uppercase'}}>{title}</td></tr>
              )
              return (
                <div style={{background:'var(--bg)',padding:'16px',display:'grid',gridTemplateColumns:'1fr 1fr',gap:20}}>
                  {afpData.length > 0 && (
                    <div style={{overflow:'hidden',borderRadius:6,border:'1px solid #cbd5e1'}}>
                      <table style={{width:'100%',fontSize:12,borderCollapse:'collapse'}}>
                        <thead>
                          <TableTitle title="Tasas AFP — Trabajadores Dependientes" />
                          <tr style={{background:'#f8fafc'}}>
                            {thS('AFP')} {thS('Trabajador',true)} {thS('Aporte Emp.',true)} {thS('Total',true)}
                          </tr>
                        </thead>
                        <tbody>
                          {afpData.map(a => (
                            <tr key={a.nombre}>
                              {tdS(a.nombre,false,true)}
                              {tdS(pct(a.tasa),true)}
                              {tdS(pct(indicadores.aporte_empleador_afp),true)}
                              {tdS(pct(a.tasa + indicadores.aporte_empleador_afp),true,true)}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                  {afcData.length > 0 && (
                    <div style={{overflow:'hidden',borderRadius:6,border:'1px solid #cbd5e1'}}>
                      <table style={{width:'100%',fontSize:12,borderCollapse:'collapse'}}>
                        <thead>
                          <TableTitle title="Seguro de Cesantía (AFC)" />
                          <tr style={{background:'#f8fafc'}}>
                            {thS('Tipo Contrato')} {thS('Empleador',true)} {thS('Trabajador',true)}
                          </tr>
                        </thead>
                        <tbody>
                          {afcData.map(tc => (
                            <tr key={tc.codigo}>
                              {tdS(tc.nombre,false,true)}
                              {tdS(pct(tc.empleador,1),true)}
                              {tdS(tc.trabajador > 0 ? pct(tc.trabajador,1) : '—',true)}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                  {tramosIU.length > 0 && (
                    <div style={{overflow:'hidden',borderRadius:6,border:'1px solid #cbd5e1',gridColumn:'1 / -1'}}>
                      <table style={{width:'100%',fontSize:12,borderCollapse:'collapse'}}>
                        <thead>
                          <TableTitle title="Tramos Impuesto Único — Renta Líquida Imponible mensual" />
                          <tr style={{background:'#f8fafc'}}>
                            {thS('Tramo')} {thS('Desde (CLP)',true)} {thS('Hasta (CLP)',true)} {thS('Factor',true)} {thS('Rebaja (CLP)',true)}
                          </tr>
                        </thead>
                        <tbody>
                          {tramosIU.map((t,i) => (
                            <tr key={i}>
                              {tdS(i+1,false,true)}
                              {tdS(fmt2(t.desde),true)}
                              {tdS(t.hasta != null ? fmt2(t.hasta) : 'y más',true)}
                              {tdS(`${(t.factor*100 % 1 === 0 ? (t.factor*100).toFixed(0) : (t.factor*100).toFixed(1))}%`,true)}
                              {tdS(fmt2(t.monto_rebaja),true)}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
              )
            })()}
          </div>
        )
      })()}

      {/* ── Registro de Asistencia ── */}
      <RegistroAsistencia
        periodo={periodo}
        centrosCosto={centrosCosto}
        centroCostoId={centroCostoId}
        setCentroCostoId={val => { setCentroCostoId(val); setCalcData(null); setEmpleadoForms({}) }}
        asistOpen={asistOpen}
        setAsistOpen={setAsistOpen}
        asistData={asistData}
        setAsistData={setAsistData}
        asistLoading={asistLoading}
        setAsistLoading={setAsistLoading}
        pendingRef={pendingRef}
        onRecalcular={() => { setTab('calcular'); cargarCalcData(centroCostoId) }}
      />

      {/* ── Lista período ── */}
      {tab === 'lista' && (
        <div className="card" style={{padding:0}}>
          <div className="table-wrap">
            <table style={{fontSize:11}}>
              <thead>
                <tr>
                  <th style={thLiqStyle}>
                    CC
                    <ExcelColumnFilter label="CC" valores={opcionesCC} seleccionados={selCC}
                      onCambiarSeleccion={setSelCC} onOrdenar={dir => setOrdenLiq({ key: 'cc', dir })} />
                  </th>
                  <th style={thLiqStyle}>
                    Trabajador
                    <ExcelColumnFilter label="Trabajador" valores={opcionesTrabajador} seleccionados={selTrabajador}
                      onCambiarSeleccion={setSelTrabajador} onOrdenar={dir => setOrdenLiq({ key: 'trabajador', dir })} />
                  </th>
                  <th style={thLiqStyle}>Período</th>
                  <th style={thLiqStyle}>Total Imponible</th>
                  <th style={thLiqStyle}>Total Haberes</th>
                  <th style={thLiqStyle}>Desc. Legales</th>
                  <th style={thLiqStyle}>Líquido a Pagar</th>
                  <th style={thLiqStyle}>
                    Estado
                    <ExcelColumnFilter label="Estado" valores={opcionesEstado} seleccionados={selEstado}
                      onCambiarSeleccion={setSelEstado} onOrdenar={dir => setOrdenLiq({ key: 'estado', dir })} />
                  </th>
                  <th style={thLiqStyle}>
                    {(selCC || selTrabajador || selEstado || ordenLiq.key) && (
                      <button className="btn btn-outline btn-sm" style={{fontSize:10,padding:'2px 6px'}}
                        title="Quitar filtros y orden"
                        onClick={() => { setSelCC(null); setSelTrabajador(null); setSelEstado(null); setOrdenLiq({ key: null, dir: 1 }) }}>✕</button>
                    )}
                  </th>
                </tr>
              </thead>
              <tbody>
                {loading && <tr><td colSpan={9} style={{textAlign:'center',padding:28,color:'var(--gray-500)'}}>Cargando…</td></tr>}
                {!loading && lista.length === 0 && (
                  <tr><td colSpan={9} style={{textAlign:'center',padding:28,color:'var(--gray-500)'}}>
                    Sin liquidaciones para {periodo}. <button className="btn btn-primary btn-sm" style={{marginLeft:8}} onClick={()=>{ setTab('calcular'); if (centroCostoId) cargarCalcData(centroCostoId) }}>Crear liquidaciones</button>
                  </td></tr>
                )}
                {!loading && lista.length > 0 && listaFiltrada.length === 0 && (
                  <tr><td colSpan={9} style={{textAlign:'center',padding:28,color:'var(--gray-500)'}}>Sin resultados para los filtros aplicados.</td></tr>
                )}
                {!loading && lista.length > 0 && (
                  <tr><td colSpan={9} style={{textAlign:'right',padding:'6px 10px',borderTop:'1px solid var(--gray-100)'}}>
                    <button className="btn btn-outline btn-sm" onClick={()=>{ setTab('calcular'); if (centroCostoId && !calcData) cargarCalcData(centroCostoId) }}>➕ Agregar más liquidaciones</button>
                  </td></tr>
                )}
                {listaFiltrada.map(l => (
                  <tr key={l.id}>
                    <td style={tdLiqStyle} title={l.cc_nombre || ''}>{l.cc_codigo || '—'}</td>
                    <td style={tdLiqStyle}>
                      {l.nombre_empleado || `Trabajador #${l.id_empleado}`}
                      {l.rut_empleado && (
                        <button className="btn btn-outline btn-sm" style={{...btnLiqStyle,marginLeft:6,padding:'1px 5px'}}
                          title={`Copiar RUT (${l.rut_empleado})`} onClick={() => copiarRut(l.rut_empleado)}>
                          {rutCopiado === l.rut_empleado ? '✅' : '📋'} RUT
                        </button>
                      )}
                    </td>
                    <td style={tdLiqStyle}>{l.periodo}</td>
                    <td style={{...tdLiqStyle,textAlign:'right'}}>{fmt(l.total_imponible)}</td>
                    <td style={{...tdLiqStyle,textAlign:'right'}}>{fmt(l.total_haberes)}</td>
                    <td style={{...tdLiqStyle,textAlign:'right',color:'var(--danger)'}}>{fmt(l.total_desc_legales)}</td>
                    <td style={{...tdLiqStyle,textAlign:'right',fontWeight:700}}>{fmt(l.liquido_a_pagar)}</td>
                    <td style={tdLiqStyle}><span className={`badge ${estadoBadge(l.estado)}`} style={{fontSize:10,padding:'1px 6px'}}>{l.estado}</span></td>
                    <td style={{...tdLiqStyle,whiteSpace:'nowrap'}}>
                      <Link to={`/liquidaciones/${l.id}`} className="btn btn-outline btn-sm" style={btnLiqStyle}>Ver</Link>
                      <button className="btn btn-outline btn-sm" style={{...btnLiqStyle,marginLeft:4}}
                        onClick={() => descargar(() => liquidacionesApi.descargarWord(l.id), `liquidacion_${l.periodo}_${l.nombre_empleado || l.id_empleado}.docx`)}>
                        ⬇️ Word
                      </button>
                      <button className="btn btn-outline btn-sm" style={{...btnLiqStyle,marginLeft:4}}
                        title="Declaración de pago en efectivo"
                        onClick={() => descargar(() => liquidacionesApi.descargarComprobanteEfectivo(l.id), `Comprobante_${l.periodo}_${l.nombre_empleado || l.id_empleado}.docx`)}>
                        🧾 Comprobante
                      </button>
                      {l.estado === 'EMITIDA' && (
                        <button className="btn btn-primary btn-sm" style={{...btnLiqStyle,marginLeft:4}}
                          onClick={() => marcarPagada(l)}>
                          💰 Pagar
                        </button>
                      )}
                      {l.estado === 'EMITIDA' && (
                        <button className="btn btn-outline btn-sm" style={{...btnLiqStyle,marginLeft:4}}
                          title="Recalcular con los indicadores (UF), el contrato y la asistencia actuales"
                          onClick={() => recalcularLiquidacion(l)}>
                          🔄
                        </button>
                      )}
                      {l.estado !== 'PAGADA' && (
                        <button className="btn btn-outline btn-sm" style={{...btnLiqStyle,marginLeft:4,color:'var(--danger)'}}
                          title="Eliminar liquidación" onClick={() => eliminarLiquidacion(l)}>
                          🗑️
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* ── Resumen de descuentos y aportes ── */}
      {tab === 'resumen' && (
        <div>
          {resumenLoading && <p style={{color:'var(--gray-500)'}}>Cargando…</p>}
          {!resumenLoading && resumen && resumen.por_trabajador.length === 0 && (
            <p style={{color:'var(--gray-500)'}}>Sin liquidaciones para {periodo}.</p>
          )}
          {!resumenLoading && resumen && resumen.por_trabajador.length > 0 && (
            <>
              <h3 style={{fontSize:15, margin:'0 0 8px'}}>Descuentos legales y aportes patronales por trabajador</h3>
              <div className="card" style={{padding:0, marginBottom:24}}>
                <div className="table-wrap">
                  <table style={{fontSize:11}}>
                    <thead>
                      <tr>
                        <th style={thLiqStyle}>CC</th>
                        <th style={thLiqStyle}>Trabajador</th>
                        <th style={thLiqStyle}>AFP</th>
                        <th style={thLiqStyle}>Salud (Isapre/Fonasa)</th>
                        <th style={thLiqStyle}>AFC Trab.</th>
                        <th style={thLiqStyle}>Impuesto Único</th>
                        <th style={thLiqStyle}>Total Desc. Trab.</th>
                        <th style={thLiqStyle}>Aportes Patronales</th>
                        <th style={thLiqStyle}>Líquido a Pagar</th>
                      </tr>
                    </thead>
                    <tbody>
                      {resumen.por_trabajador.map(r => (
                        <tr key={r.id_liquidacion}>
                          <td style={tdLiqStyle} title={r.cc_nombre || ''}>{r.cc_codigo || '—'}</td>
                          <td style={tdLiqStyle}>{r.nombre_empleado}</td>
                          <td style={tdLiqStyle} title={r.afp_nombre || ''}>{fmt(r.descuento_afp)}</td>
                          <td style={tdLiqStyle} title={r.isapre_nombre || ''}>{fmt(Number(r.descuento_salud) + Number(r.adicional_salud))}</td>
                          <td style={tdLiqStyle}>{fmt(r.afc_trabajador)}</td>
                          <td style={tdLiqStyle}>{fmt(r.impuesto_unico)}</td>
                          <td style={{...tdLiqStyle, fontWeight:700, color:'var(--danger)'}}>{fmt(r.total_desc_legales)}</td>
                          <td style={tdLiqStyle}>{fmt(r.total_aportes_patronales)}</td>
                          <td style={{...tdLiqStyle, fontWeight:700}}>{fmt(r.liquido_a_pagar)}</td>
                        </tr>
                      ))}
                    </tbody>
                    <tfoot>
                      <tr style={{fontWeight:700, borderTop:'2px solid var(--gray-300)'}}>
                        <td colSpan={2} style={{...tdLiqStyle, textAlign:'right'}}>Totales</td>
                        <td style={tdLiqStyle}>{fmt(resumen.por_trabajador.reduce((s,r)=>s+Number(r.descuento_afp),0))}</td>
                        <td style={tdLiqStyle}>{fmt(resumen.por_trabajador.reduce((s,r)=>s+Number(r.descuento_salud)+Number(r.adicional_salud),0))}</td>
                        <td style={tdLiqStyle}>{fmt(resumen.por_trabajador.reduce((s,r)=>s+Number(r.afc_trabajador),0))}</td>
                        <td style={tdLiqStyle}>{fmt(resumen.por_trabajador.reduce((s,r)=>s+Number(r.impuesto_unico),0))}</td>
                        <td style={{...tdLiqStyle, color:'var(--danger)'}}>{fmt(resumen.por_trabajador.reduce((s,r)=>s+Number(r.total_desc_legales),0))}</td>
                        <td style={tdLiqStyle}>{fmt(resumen.por_trabajador.reduce((s,r)=>s+Number(r.total_aportes_patronales),0))}</td>
                        <td style={tdLiqStyle}>{fmt(resumen.por_trabajador.reduce((s,r)=>s+Number(r.liquido_a_pagar),0))}</td>
                      </tr>
                    </tfoot>
                  </table>
                </div>
              </div>

              <h3 style={{fontSize:15, margin:'0 0 8px'}}>Resumen para pago a instituciones, por Centro de Costo</h3>
              {Object.entries(
                resumen.por_institucion.reduce((acc, r) => {
                  const key = `${r.cc_codigo || '—'}|${r.cc_nombre || ''}`
                  ;(acc[key] = acc[key] || []).push(r)
                  return acc
                }, {})
              ).map(([key, filas]) => {
                const [cc_codigo, cc_nombre] = key.split('|')
                const totalCC = filas.reduce((s, r) => s + Number(r.monto), 0)
                const SECCIONES = [
                  ['SII', 'SII — Impuesto Único'], ['SEGURO_SOCIAL', 'Seguro Social'], ['AFP', 'AFP'],
                  ['AFC', 'AFC'], ['SALUD', 'Isapre / Fonasa'], ['MUTUAL', 'Mutual'], ['APV', 'APV'],
                ]
                const conocidas = SECCIONES.map(([t]) => t)
                const otras = [...new Set(filas.map(r => r.tipo).filter(t => !conocidas.includes(t)))].map(t => [t, t])
                const totalSII = filas.filter(r => r.tipo === 'SII').reduce((s, r) => s + Number(r.monto), 0)
                const cabecera = { background:'#f59e0b', color:'#fff', fontWeight:700, padding:'6px 10px' }
                return (
                  <div key={key} className="card" style={{padding:0, marginBottom:16}}>
                    <div style={{padding:'10px 14px', fontWeight:600, fontSize:13, borderBottom:'1px solid var(--gray-100)'}}>
                      {cc_codigo} {cc_nombre && `— ${cc_nombre}`}
                    </div>
                    <div className="table-wrap">
                      <table style={{fontSize:12, width:'100%'}}>
                        <tbody>
                          {[...SECCIONES, ...otras].map(([tipo, titulo]) => {
                            const filasTipo = filas.filter(r => r.tipo === tipo && Number(r.monto) !== 0)
                            if (!filasTipo.length) return null
                            const sub = filasTipo.reduce((s, r) => s + Number(r.monto), 0)
                            return (
                              <Fragment key={tipo}>
                                <tr><td style={cabecera}>{titulo}</td><td style={{...cabecera, textAlign:'right'}}>Total a Pagar</td></tr>
                                {filasTipo.map((r, i) => (
                                  <tr key={i}>
                                    <td style={tdLiqStyle}>{r.institucion}</td>
                                    <td style={{...tdLiqStyle, textAlign:'right'}}>{fmt(r.monto)}</td>
                                  </tr>
                                ))}
                                <tr style={{background:'var(--gray-100)'}}>
                                  <td style={tdLiqStyle}></td>
                                  <td style={{...tdLiqStyle, textAlign:'right', fontWeight:700}}>{tipo === 'AFP' ? 'Total AFP' : 'subTotal'} {fmt(sub)}</td>
                                </tr>
                              </Fragment>
                            )
                          })}
                        </tbody>
                        <tfoot>
                          <tr style={{fontWeight:700, borderTop:'1px solid var(--gray-300)'}}>
                            <td style={{...tdLiqStyle, textAlign:'right'}}>Total a pagar Previred {cc_codigo}</td>
                            <td style={{...tdLiqStyle, textAlign:'right'}}>{fmt(totalCC - totalSII)}</td>
                          </tr>
                          <tr style={{fontWeight:700}}>
                            <td style={{...tdLiqStyle, textAlign:'right'}}>Total {cc_codigo} (Previred + SII)</td>
                            <td style={{...tdLiqStyle, textAlign:'right'}}>{fmt(totalCC)}</td>
                          </tr>
                        </tfoot>
                      </table>
                    </div>
                  </div>
                )
              })}
            </>
          )}
        </div>
      )}

      {/* ── Crear liquidaciones por CC ── */}
      {tab === 'calcular' && (
        <div>
          {/* CC tomado de la asistencia */}
          <div className="card" style={{marginBottom:16,display:'flex',gap:12,alignItems:'center',flexWrap:'wrap',padding:'14px 16px'}}>
            <strong style={{fontSize:14}}>Centro de Costo</strong>
            {centroCostoId
              ? <span style={{fontSize:14,fontWeight:600,color:'var(--primary)'}}>
                  {centrosCosto.find(c => String(c.id) === String(centroCostoId))?.nombre || `CC #${centroCostoId}`}
                </span>
              : <span style={{fontSize:13,color:'var(--gray-500)'}}>Selecciona un CC en el Registro de Asistencia</span>
            }
            <button className="btn btn-primary" disabled={!centroCostoId || calcLoading} onClick={() => cargarCalcData(centroCostoId)}>
              {calcLoading ? 'Cargando…' : '📋 Crear Liquidaciones del CC'}
            </button>
          </div>

          {calcMsg && (
            <div style={{padding:'10px 14px',borderRadius:6,marginBottom:12,
              background: calcMsg.startsWith('✅') ? '#dcfce7' : '#fee2e2',
              color:      calcMsg.startsWith('✅') ? '#15803d' : '#b91c1c'}}>{calcMsg}</div>
          )}

          {calcData && calcData.empleados.length === 0 && (
            <p style={{color:'var(--gray-500)',padding:8}}>No hay trabajadores activos en este CC para {periodo}.</p>
          )}

          {calcData && calcData.empleados.map(emp => {
            const ef = empleadoForms[emp.id]
            if (!ef) return null
            // Card ya emitido: mostrar solo badge verde
            if (ef.emitido) return (
              <div key={emp.id} style={{border:'1px solid #bbf7d0',borderRadius:8,marginBottom:12,
                background:'#f0fdf4',padding:'10px 16px',display:'flex',alignItems:'center',gap:12}}>
                <span style={{fontSize:14,fontWeight:600,color:'#15803d'}}>✅ {emp.nombre}</span>
                <span style={{fontSize:12,color:'#16a34a'}}>Liquidación emitida</span>
                {ef.liqId && (
                  <Link to={`/liquidaciones/${ef.liqId}`} className="btn btn-outline btn-sm"
                    style={{marginLeft:'auto',fontSize:12}}>
                    Ver / Descargar Word →
                  </Link>
                )}
              </div>
            )

            // Días INHÁBIL que el trabajador marcó como VERDE = trabajó en feriado/fin de semana → HH.EE
            const rojoDias = emp.asistencia.map((s,i) => (calcData.tipo_dia[i] === 'INHABIL' && s === 'VERDE') ? i+1 : null).filter(Boolean)
            const rojoFaltanHE = rojoDias.some(d => {
              const hd = ef.he_days[d] || {h50:0,h100:0}
              return (Number(hd.h50)||0) === 0 && (Number(hd.h100)||0) === 0
            })
            const prev = calcPreviews[emp.id]
            const emitOk = !!prev

            return (
              <div key={emp.id} style={{border:'1px solid #cbd5e1',borderRadius:8,marginBottom:12,overflow:'hidden'}}>
                {/* Card header */}
                <div style={{background:'#f8fafc',padding:'10px 16px',display:'flex',justifyContent:'space-between',alignItems:'center',cursor:'pointer'}}
                  onClick={() => setEF(emp.id, {expanded: !ef.expanded})}>
                  <div style={{display:'flex',gap:16,alignItems:'center',flexWrap:'wrap'}}>
                    <strong style={{fontSize:14}}>{emp.nombre}</strong>
                    <span style={{fontSize:12,color:'var(--gray-500)'}}>Días trabajados: <strong>{ef.dias_trabajados}</strong></span>
                    {rojoDias.length > 0 && (
                      <span style={{fontSize:12,color:'#dc2626'}}>
                        ⚠️ {rojoDias.length} día{rojoDias.length>1?'s':''} festivo{rojoDias.length>1?'s':''} trabajado{rojoDias.length>1?'s':''}
                        {rojoFaltanHE ? ' — falta ingresar HH.EE' : ''}
                      </span>
                    )}
                    {emitOk && <span style={{fontSize:12,color:'#16a34a'}}>✔ Calculado: {fmt(prev.resultado.liquido_a_pagar)}</span>}
                  </div>
                  <div style={{display:'flex',alignItems:'center',gap:10}}>
                    <button type="button" title="Desactivar trabajador (ya no está activo)"
                      onClick={e => { e.stopPropagation(); desactivarTrabajador(emp) }}
                      style={{background:'none',border:'none',cursor:'pointer',fontSize:14,color:'var(--danger,#dc2626)',padding:2,lineHeight:1}}>
                      🗑️
                    </button>
                    <span style={{fontSize:11,color:'var(--gray-500)'}}>{ef.expanded ? '▲' : '▼'}</span>
                  </div>
                </div>

                {ef.expanded && (
                  <div style={{padding:16,display:'grid',gridTemplateColumns: prev ? '1fr 1fr' : '1fr',gap:20}}>
                    {/* Formulario */}
                    <div>
                      <div style={{display:'grid',gridTemplateColumns:'1fr 1fr',gap:12,marginBottom:12}}>
                        <div className="form-group">
                          <label className="form-label">Días Trabajados</label>
                          <input className="input" type="number" value={ef.dias_trabajados}
                            onChange={e => {
                              const dias = Number(e.target.value)
                              setEF(emp.id, {
                                dias_trabajados: dias,
                                colacion:     Math.round(ef.colacion_base     / 30 * dias),
                                movilizacion: Math.round(ef.movilizacion_base / 30 * dias),
                                viaticos:     Math.round(ef.viaticos_base     / 30 * dias),
                              })
                            }} />
                        </div>
                        {[
                          ['colacion',    'Colación',    ef.colacion_base],
                          ['movilizacion','Movilización',ef.movilizacion_base],
                          ['viaticos',   'Viáticos',    ef.viaticos_base],
                        ].map(([k,label,base]) => (
                          <div key={k} className="form-group">
                            <label className="form-label">
                              {label}
                              {base > 0 && <span style={{fontSize:10,color:'var(--gray-400)',marginLeft:4}}>({fmt(base)}/30×{ef.dias_trabajados})</span>}
                            </label>
                            <input className="input" type="number" value={ef[k]}
                              onChange={e => setEF(emp.id, {[k]: Number(e.target.value)})} />
                          </div>
                        ))}
                        {[
                          ['aguinaldo','Aguinaldo'],
                          ['anticipo','Anticipo'],
                          ['prestamo','Préstamo'],
                        ].map(([k,label]) => (
                          <div key={k} className="form-group">
                            <label className="form-label">{label}</label>
                            <input className="input" type="number" value={ef[k]}
                              onChange={e => setEF(emp.id, {[k]: Number(e.target.value)})} />
                          </div>
                        ))}
                        <div className="form-group" style={{gridColumn:'1/-1'}}>
                          <label className="form-label">Observación</label>
                          <input className="input" value={ef.observacion}
                            onChange={e => setEF(emp.id, {observacion: e.target.value})} />
                        </div>
                      </div>

                      <div style={{display:'grid',gridTemplateColumns:'1fr 1fr',gap:12,marginBottom:12}}>
                        <div style={{border:'1px solid var(--gray-200)',borderRadius:6,padding:10}}>
                          <div style={{fontWeight:600,fontSize:12,marginBottom:6}}>Bono Imponible</div>
                          <div className="form-group" style={{marginBottom:8}}>
                            <label className="form-label">Monto</label>
                            <input className="input" type="number" value={ef.bono_imponible}
                              onChange={e => setEF(emp.id, {bono_imponible: Number(e.target.value)})} />
                          </div>
                          <div className="form-group" style={{marginBottom:0}}>
                            <label className="form-label">Bono por…</label>
                            <input className="input" placeholder="ej. responsabilidad, turno, meta" value={ef.bono_imponible_glosa}
                              onChange={e => setEF(emp.id, {bono_imponible_glosa: e.target.value})} />
                          </div>
                        </div>
                        <div style={{border:'1px solid var(--gray-200)',borderRadius:6,padding:10}}>
                          <div style={{fontWeight:600,fontSize:12,marginBottom:6}}>Bono No Imponible</div>
                          <div className="form-group" style={{marginBottom:8}}>
                            <label className="form-label">Monto</label>
                            <input className="input" type="number" value={ef.bono_no_imponible}
                              onChange={e => setEF(emp.id, {bono_no_imponible: Number(e.target.value)})} />
                          </div>
                          <div className="form-group" style={{marginBottom:0}}>
                            <label className="form-label">Bono por…</label>
                            <input className="input" placeholder="ej. movilización extra, colación extra" value={ef.bono_no_imponible_glosa}
                              onChange={e => setEF(emp.id, {bono_no_imponible_glosa: e.target.value})} />
                          </div>
                        </div>
                      </div>

                      {rojoDias.length > 0 && (() => {
                        const vh = valorHH(emp)
                        const base = Math.max(emp.sueldo_base || 0, indicadores?.sueldo_minimo || 0)
                        const hs = emp.horas_semanales || 42
                        const factor = Math.round((1/30 * 28/(hs * 4)) * 1e6) / 1e6
                        const valorHora = vh
                        const totalClp50  = Object.values(ef.he_days).reduce((s,d) => s + Math.round((Number(d.h50 )||0) * valorHora * 1.5), 0)
                        const totalClp100 = Object.values(ef.he_days).reduce((s,d) => s + Math.round((Number(d.h100)||0) * valorHora * 2.0), 0)
                        return (
                          <div style={{border:'1px solid #fca5a5',borderRadius:6,padding:12,background:'#fff8f8',marginBottom:12}}>
                            <div style={{fontWeight:600,fontSize:12,color:'#dc2626',marginBottom:4}}>
                              ⚠️ Días festivos/fines de semana trabajados — ingresa las horas extra
                            </div>
                            <div style={{fontSize:11,color:'var(--gray-500)',marginBottom:8}}>
                              Base: {fmt(base)} · Factor: {factor} (1/30×28/{hs*4}) · Valor HH: {fmt(Math.round(vh))} · ×1,5: {fmt(Math.round(vh*1.5))} · ×2: {fmt(Math.round(vh*2))}
                            </div>
                            {rojoDias.map(dia => {
                              const d = new Date(Number(periodo.split('-')[0]), Number(periodo.split('-')[1])-1, dia)
                              const hd = ef.he_days[dia] || {h50:0, h100:0}
                              const clp50  = Math.round((Number(hd.h50 )||0) * valorHora * 1.5)
                              const clp100 = Math.round((Number(hd.h100)||0) * valorHora * 2.0)
                              return (
                                <div key={dia} style={{display:'grid',gridTemplateColumns:'80px 1fr 1fr',gap:8,alignItems:'center',marginBottom:6}}>
                                  <span style={{fontSize:12,fontWeight:500}}>
                                    {['Dom','Lun','Mar','Mié','Jue','Vie','Sáb'][d.getDay()]} {dia}
                                  </span>
                                  <div style={{display:'flex',gap:4,alignItems:'center'}}>
                                    <label style={{fontSize:11,color:'var(--gray-500)',whiteSpace:'nowrap'}}>HH.EE 50%</label>
                                    <input type="number" min="0" step="0.5"
                                      style={{width:56,padding:'3px 6px',border:'1px solid #fca5a5',borderRadius:4,fontSize:12}}
                                      value={hd.h50} onChange={e => setHeDia(emp.id, dia, {h50: e.target.value})} />
                                    <span style={{fontSize:11,color:'#dc2626',whiteSpace:'nowrap'}}>{clp50>0 ? fmt(clp50) : ''}</span>
                                  </div>
                                  <div style={{display:'flex',gap:4,alignItems:'center'}}>
                                    <label style={{fontSize:11,color:'var(--gray-500)',whiteSpace:'nowrap'}}>HH.EE 100%</label>
                                    <input type="number" min="0" step="0.5"
                                      style={{width:56,padding:'3px 6px',border:'1px solid #fca5a5',borderRadius:4,fontSize:12}}
                                      value={hd.h100} onChange={e => setHeDia(emp.id, dia, {h100: e.target.value})} />
                                    <span style={{fontSize:11,color:'#dc2626',whiteSpace:'nowrap'}}>{clp100>0 ? fmt(clp100) : ''}</span>
                                  </div>
                                </div>
                              )
                            })}
                            <div style={{fontSize:11,color:'#b91c1c',marginTop:6,fontWeight:500}}>
                              Total HH.EE 50%: {fmt(totalClp50)} · Total HH.EE 100%: {fmt(totalClp100)}
                            </div>
                          </div>
                        )
                      })()}

                      <div style={{display:'flex',gap:8}}>
                        <button className="btn btn-primary" onClick={() => calcularEmp(emp.id)}>Calcular</button>
                        {emitOk && (
                          <button className="btn btn-primary" style={{background:'#16a34a',borderColor:'#16a34a'}}
                            onClick={() => emitirEmp(emp.id)} disabled={!!emitiendo[emp.id]}>
                            {emitiendo[emp.id] ? 'Emitiendo…' : '✅ Emitir Liquidación'}
                          </button>
                        )}
                      </div>
                    </div>

                    {/* Preview resultado */}
                    {prev && (
                      <div>
                        <p style={{fontSize:12,color:'var(--gray-500)',marginBottom:12}}>{prev.empleado.rut} · Período {prev.periodo}</p>
                        <Section title="Haberes Imponibles">
                          <Row label="Sueldo Base"   v={prev.haberes.sueldo_base} />
                          <Row label="Gratificación" v={prev.haberes.gratificacion} />
                          {prev.haberes.horas_extra_50>0  && <Row label="HH.EE 50%"  v={prev.haberes.horas_extra_50} />}
                          {prev.haberes.horas_extra_100>0 && <Row label="HH.EE 100%" v={prev.haberes.horas_extra_100} />}
                          {prev.haberes.aguinaldo>0       && <Row label="Aguinaldo"  v={prev.haberes.aguinaldo} />}
                          {prev.haberes.bono_imponible>0  && <Row label={prev.haberes.bono_imponible_glosa ? `Bono: ${prev.haberes.bono_imponible_glosa}` : 'Bono Imponible'} v={prev.haberes.bono_imponible} />}
                          <Row label="Total Imponible" v={prev.haberes.total_imponible} bold />
                        </Section>
                        <Section title="Haberes No Imponibles">
                          {prev.haberes.colacion>0     && <Row label="Colación"     v={prev.haberes.colacion} />}
                          {prev.haberes.movilizacion>0 && <Row label="Movilización" v={prev.haberes.movilizacion} />}
                          {prev.haberes.viaticos>0     && <Row label="Viáticos"     v={prev.haberes.viaticos} />}
                          {prev.haberes.bono_no_imponible>0 && <Row label={prev.haberes.bono_no_imponible_glosa ? `Bono: ${prev.haberes.bono_no_imponible_glosa}` : 'Bono No Imponible'} v={prev.haberes.bono_no_imponible} />}
                          <Row label="Total Haberes" v={prev.haberes.total_haberes} bold />
                        </Section>
                        <Section title="Descuentos Legales" red>
                          <Row label={`AFP (${(prev.indicadores.tasa_afp*100).toFixed(2)}%)`} v={prev.descuentos_legales.afp} red />
                          <Row label="Salud (7%)"       v={prev.descuentos_legales.salud} red />
                          {prev.descuentos_legales.adicional_salud>0 && <Row label="Adic. Salud Isapre" v={prev.descuentos_legales.adicional_salud} red />}
                          {prev.descuentos_legales.afc_trabajador>0 && <Row label="AFC Trabajador"     v={prev.descuentos_legales.afc_trabajador} red />}
                          <Row label="Base Tributaria"  v={prev.descuentos_legales.base_tributaria} />
                          <Row label="Impuesto Único"   v={prev.descuentos_legales.impuesto_unico} red />
                          <Row label="Total Descuentos" v={prev.descuentos_legales.total} bold red />
                        </Section>
                        {prev.otros_descuentos.total>0 && (
                          <Section title="Otros Descuentos">
                            {prev.otros_descuentos.anticipo>0 && <Row label="Anticipo" v={prev.otros_descuentos.anticipo} red />}
                            {prev.otros_descuentos.prestamo>0 && <Row label="Préstamo" v={prev.otros_descuentos.prestamo} red />}
                            <Row label="Total" v={prev.otros_descuentos.total} bold red />
                          </Section>
                        )}
                        <div style={{background:'var(--primary)',color:'#fff',borderRadius:'var(--radius)',padding:'12px 16px',display:'flex',justifyContent:'space-between',alignItems:'center',marginTop:8}}>
                          <span style={{fontWeight:600}}>LÍQUIDO A PAGAR</span>
                          <span style={{fontSize:20,fontWeight:700}}>{fmt(prev.resultado.liquido_a_pagar)}</span>
                        </div>
                        <Section title="Aportes Patronales">
                          <Row label="AFC Empleador"    v={prev.costos_empleador.afc_empleador} />
                          <Row label="SIS"              v={prev.costos_empleador.sis} />
                          <Row label="Aporte AFP"       v={prev.costos_empleador.aporte_empleador_afp} />
                          <Row label="Seguro Social"    v={prev.costos_empleador.seguro_social} />
                          <Row label="Rentabilidad Protegida" v={prev.costos_empleador.rentabilidad_protegida} />
                          <Row label="Mutual"           v={prev.costos_empleador.mutual} />
                          <Row label="Total Patronal"   v={prev.costos_empleador.total} bold />
                        </Section>
                      </div>
                    )}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      )}

      {licenciasOpen && (
        <div style={{position:'fixed',inset:0,background:'rgba(0,0,0,0.4)',zIndex:1000,display:'flex',alignItems:'center',justifyContent:'center'}}
          onClick={() => setLicenciasOpen(false)}>
          <div style={{background:'var(--bg)',borderRadius:8,maxWidth:700,width:'90%',maxHeight:'80vh',overflow:'auto',padding:20}}
            onClick={e => e.stopPropagation()}>
            <div style={{display:'flex',justifyContent:'space-between',alignItems:'center',marginBottom:12}}>
              <h3 style={{margin:0}}>🩺 Licencias médicas — {periodo}</h3>
              <button className="btn btn-outline btn-sm" onClick={() => setLicenciasOpen(false)}>Cerrar</button>
            </div>
            <p style={{fontSize:12,color:'var(--gray-500)',marginTop:0}}>
              Trabajadores con días marcados "L" en el Registro de Asistencia de este período.
              La RIMA (Renta Imponible del Mes Anterior al inicio de la licencia) es la base que
              corresponde usar para declarar las cotizaciones de AFP/AFC de esos días en Previred —
              complétala tú manualmente ahí, este sistema todavía no genera esa parte del archivo
              automáticamente.
            </p>
            {licenciasLoading ? <p>Cargando…</p> : licenciasData?.error ? (
              <p style={{color:'#dc2626'}}>Error al cargar licencias del período.</p>
            ) : !licenciasData?.trabajadores?.length ? (
              <p style={{color:'var(--gray-500)'}}>Sin licencias registradas en {periodo}.</p>
            ) : (
              <table style={{width:'100%',fontSize:13,borderCollapse:'collapse'}}>
                <thead>
                  <tr style={{background:'#f8fafc'}}>
                    <th style={{textAlign:'left',padding:'6px 8px'}}>Trabajador</th>
                    <th style={{textAlign:'left',padding:'6px 8px'}}>Desde</th>
                    <th style={{textAlign:'left',padding:'6px 8px'}}>Hasta</th>
                    <th style={{textAlign:'right',padding:'6px 8px'}}>Días</th>
                    <th style={{textAlign:'right',padding:'6px 8px'}}>RIMA ({licenciasData.trabajadores[0]?.periodo_rima})</th>
                  </tr>
                </thead>
                <tbody>
                  {licenciasData.trabajadores.map(t => (
                    <tr key={t.id_empleado} style={{borderTop:'1px solid #e5e7eb'}}>
                      <td style={{padding:'6px 8px'}}>{t.nombre}</td>
                      <td style={{padding:'6px 8px'}}>{t.fecha_desde}</td>
                      <td style={{padding:'6px 8px'}}>
                        {t.fecha_hasta}{!t.rango_continuo && <span title="Los días de licencia no son consecutivos" style={{marginLeft:4}}>⚠️</span>}
                      </td>
                      <td style={{padding:'6px 8px',textAlign:'right'}}>{t.dias_licencia}</td>
                      <td style={{padding:'6px 8px',textAlign:'right'}}>
                        {t.rima != null ? `$${Number(t.rima).toLocaleString('es-CL')}` : <span style={{color:'#dc2626'}}>sin liquidación previa</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </div>
      )}
    </div>
  )
}

function Section({title, children, red}) {
  return (
    <div style={{marginBottom:12}}>
      <div style={{fontSize:11,fontWeight:600,textTransform:'uppercase',letterSpacing:'.05em',
        color: red ? 'var(--danger)' : 'var(--gray-500)', marginBottom:4}}>{title}</div>
      <div style={{background:'var(--gray-50)',borderRadius:6,padding:'8px 12px'}}>{children}</div>
    </div>
  )
}

function Row({label, v, bold, red}) {
  return (
    <div style={{display:'flex',justifyContent:'space-between',padding:'3px 0',
      fontWeight: bold ? 700 : 400,
      color: red && v > 0 ? 'var(--danger)' : 'inherit',
      borderTop: bold ? '1px solid var(--gray-200)' : 'none',
      marginTop: bold ? 4 : 0
    }}>
      <span>{label}</span>
      <span>{red && v > 0 ? '-' : ''}{fmt(v)}</span>
    </div>
  )
}
