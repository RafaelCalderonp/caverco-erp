"""
Caverco ERP — Router Liquidaciones
Endpoints: calcular preview, emitir, listar por período, detalle, indicadores Previred.
"""
from fastapi import APIRouter, Depends, HTTPException, Query, BackgroundTasks
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload
from pydantic import BaseModel
from typing import List, Optional
from decimal import Decimal
from datetime import date, timedelta
import calendar
import logging

from app.core.database import get_db
from app.core.security import get_current_user, require_roles
from app.models.rrhh import Empleado, Liquidacion, Empresa, ValorUfUtm, Contrato, AFP, Isapre, TipoContrato, RegistroAsistencia
from app.utils.feriados import es_habil
from app.services.liquidaciones import (
    EntradaLiquidacion, IndicadoresPrevired, calcular_liquidacion, calcular_finiquito, _r
)
from app.services.indicadores import asegurar_indicadores, construir_indicadores, obtener_valor_periodo, obtener_tramos_periodo, refrescar_indicadores, verificar_uf_utm, exigir_uf_utm
from app.services.previred_export import generar_csv_previred
from app.services.libro_remuneraciones import generar_csv_libro_remuneraciones, nombre_archivo
from app.services.liquidacion_word import generar_liquidacion_docx, generar_cc_docx, generar_comprobante_efectivo_docx

log = logging.getLogger(__name__)
router = APIRouter(prefix="/liquidaciones", tags=["Liquidaciones"], dependencies=[Depends(get_current_user)])


# ── Schemas de entrada/salida ────────────────────────────────────────────

class LiquidacionPreviewRequest(BaseModel):
    id_empleado:     int
    periodo:         str           # YYYY-MM
    dias_trabajados: int = 30
    horas_extra_50:  Decimal = Decimal("0")
    horas_extra_100: Decimal = Decimal("0")
    aguinaldo:       Decimal = Decimal("0")
    bono_imponible:        Decimal = Decimal("0")
    bono_imponible_glosa:  Optional[str] = None
    colacion:        Decimal = Decimal("0")
    movilizacion:    Decimal = Decimal("0")
    viaticos:        Decimal = Decimal("0")
    asig_familiar:   Decimal = Decimal("0")
    otros_haberes:   Decimal = Decimal("0")
    bono_no_imponible:       Decimal = Decimal("0")
    bono_no_imponible_glosa: Optional[str] = None
    anticipo:        Decimal = Decimal("0")
    prestamo:        Decimal = Decimal("0")
    otros_descuentos:Decimal = Decimal("0")
    observacion:     Optional[str] = None
    id_centro_costo: Optional[int] = None  # CC desde el que se calculó (Registro de Asistencia); prioridad sobre el del contrato

class FiniquitoRequest(BaseModel):
    id_contrato: int
    fecha_ultimo_feriado: Optional[date] = None   # default: fecha_inicio del contrato
    procede_indemnizacion_anos_servicio: bool = False
    procede_aviso_previo: bool = False
    dias_feriado_anual: int = 15

class LiquidacionOut(BaseModel):
    id: int
    id_empleado: int
    periodo: str
    sueldo_base: Decimal
    gratificacion: Decimal
    horas_extra_50: Decimal
    horas_extra_100: Decimal
    aguinaldo: Decimal
    bono_imponible: Decimal = Decimal("0")
    bono_imponible_glosa: Optional[str] = None
    total_imponible: Decimal
    colacion: Decimal
    movilizacion: Decimal
    viaticos: Decimal
    asig_familiar: Decimal
    otros_haberes: Decimal
    bono_no_imponible: Decimal = Decimal("0")
    bono_no_imponible_glosa: Optional[str] = None
    total_haberes: Decimal
    descuento_afp: Decimal
    descuento_salud: Decimal
    adicional_salud: Decimal
    impuesto_unico: Decimal
    afc_trabajador: Decimal
    total_desc_legales: Decimal
    anticipo: Decimal
    prestamo: Decimal
    total_otros_desc: Decimal
    base_tributaria: Decimal
    liquido_a_pagar: Decimal
    dias_trabajados: int
    estado: str
    observacion: Optional[str] = None
    nombre_empleado: Optional[str] = None   # enriquecido en el endpoint de lista
    rut_empleado: Optional[str] = None      # enriquecido en el endpoint de lista
    cc_codigo: Optional[str] = None         # enriquecido en el endpoint de lista
    cc_nombre: Optional[str] = None         # enriquecido en el endpoint de lista
    model_config = {"from_attributes": True}


# ── Helpers ──────────────────────────────────────────────────────────────

async def _verificar_periodo_abierto(periodo: str, db: AsyncSession):
    result = await db.execute(select(ValorUfUtm).where(ValorUfUtm.periodo == periodo))
    val = result.scalar_one_or_none()
    if val and val.cerrado:
        raise HTTPException(409, f"El período {periodo} está cerrado y no admite nuevas liquidaciones ni pagos")


async def _get_empleado(id: int, db: AsyncSession) -> Empleado:
    result = await db.execute(
        select(Empleado)
        .options(selectinload(Empleado.afp_rel), selectinload(Empleado.isapre_rel),
                 selectinload(Empleado.tipo_contrato_rel))
        .where(Empleado.id == id)
    )
    emp = result.scalar_one_or_none()
    if not emp:
        raise HTTPException(404, "Trabajador no encontrado")
    return emp

def _periodo_anterior(periodo: str) -> str:
    year, month = int(periodo[:4]), int(periodo[5:7])
    year, month = (year - 1, 12) if month == 1 else (year, month - 1)
    return f"{year:04d}-{month:02d}"


def _primer_dia_habil_mes_siguiente(periodo: str) -> date:
    """Primer día hábil del mes siguiente al período YYYY-MM (para el
    comprobante de pago en efectivo: se paga al día hábil siguiente al
    cierre del mes de la remuneración)."""
    year, month = int(periodo[:4]), int(periodo[5:7])
    year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    d = date(year, month, 1)
    while not es_habil(d):
        d += timedelta(days=1)
    return d


async def _contrato_del_periodo(emp: Empleado, periodo: str, db: AsyncSession) -> Optional[Contrato]:
    """Contrato que estuvo vigente durante el período (no necesariamente el
    que hoy figura como estado=='vigente': uno finiquitado dentro del mismo
    mes también aporta su sueldo_bruto para la liquidación de ese mes)."""
    year, month = int(periodo[:4]), int(periodo[5:7])
    fin_periodo = date(year, month, calendar.monthrange(year, month)[1])
    result = await db.execute(
        select(Contrato)
        .where(
            Contrato.id_empleado == emp.id,
            Contrato.fecha_inicio <= fin_periodo,
            or_(
                Contrato.fecha_termino_real.is_(None),
                Contrato.fecha_termino_real >= date(year, month, 1),
            ),
        )
        .options(selectinload(Contrato.tipo_contrato_rel))
        .order_by(Contrato.fecha_inicio.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


def _build_entrada(emp: Empleado, req: LiquidacionPreviewRequest, contrato: Optional[Contrato] = None) -> EntradaLiquidacion:
    afp_nombre = emp.afp_rel.nombre if emp.afp_rel else "Cuprum"
    tc_contrato = getattr(contrato, "tipo_contrato_rel", None) if contrato is not None else None
    tipo       = (tc_contrato or emp.tipo_contrato_rel).codigo if (tc_contrato or emp.tipo_contrato_rel) else "POR_OBRA"
    es_fonasa  = emp.isapre_rel.es_fonasa if emp.isapre_rel else True
    sueldo_base = contrato.sueldo_bruto if contrato else (emp.sueldo_base or Decimal("0"))
    return EntradaLiquidacion(
        nombre_empleado  = f"{emp.nombres} {emp.apellido_paterno}",
        rut              = emp.rut,
        tipo_contrato    = tipo,
        afp_nombre       = afp_nombre,
        es_fonasa        = es_fonasa,
        valor_isapre_uf  = emp.valor_isapre_uf or Decimal("0"),
        dias_trabajados  = req.dias_trabajados,
        sueldo_base      = sueldo_base,
        horas_extra_50   = req.horas_extra_50,
        horas_extra_100  = req.horas_extra_100,
        aguinaldo        = req.aguinaldo,
        bono_imponible       = req.bono_imponible,
        bono_imponible_glosa = req.bono_imponible_glosa or "",
        colacion         = req.colacion,
        movilizacion     = req.movilizacion,
        viaticos         = req.viaticos,
        asig_familiar    = req.asig_familiar,
        otros_haberes    = req.otros_haberes,
        bono_no_imponible       = req.bono_no_imponible,
        bono_no_imponible_glosa = req.bono_no_imponible_glosa or "",
        anticipo         = req.anticipo,
        prestamo         = req.prestamo,
        otros_descuentos = req.otros_descuentos,
        apv              = emp.apv_monto or Decimal("0"),
        apv_regimen      = getattr(emp, "apv_regimen", None) or "B",
    )


# ── Endpoints ────────────────────────────────────────────────────────────

@router.get("/indicadores/{periodo}")
async def obtener_indicadores_periodo(periodo: str, db: AsyncSession = Depends(get_db)):
    """
    Retorna los indicadores previsionales versionados del período (YYYY-MM)
    desde erp.valores_uf_utm / erp.tramos_impuesto_unico. Si el período no
    existe aún, se siembra automáticamente desde Previred/fallback y queda
    registrado para trazabilidad.
    """
    await asegurar_indicadores(db, periodo)
    val    = await obtener_valor_periodo(db, periodo)
    if not val.cerrado:
        val = await verificar_uf_utm(db, periodo)
    tramos = await obtener_tramos_periodo(db, periodo)
    afps_res = await db.execute(select(AFP).where(AFP.activa == True).order_by(AFP.nombre))
    afps = afps_res.scalars().all()
    tc_res = await db.execute(select(TipoContrato).order_by(TipoContrato.nombre))
    tipos_contrato = tc_res.scalars().all()
    uta = float(val.valor_utm) * 12
    return {
        "periodo": periodo,
        "fuente": val.fuente,
        "cerrado": val.cerrado,
        "uf_verificada": val.uf_verificada,
        "utm_verificada": val.utm_verificada,
        "indicadores": {
            "uf": float(val.valor_uf), "utm": float(val.valor_utm), "uta": round(uta),
            "sueldo_minimo": float(val.sueldo_minimo), "tope_gratif": float(val.tope_gratificacion),
            "renta_tope_afp": float(val.renta_tope_afp), "renta_tope_afc": float(val.renta_tope_afc),
            "sis": float(val.sis), "aporte_empleador_afp": float(val.aporte_empleador_afp),
            "seguro_social": float(val.seguro_social),
            "rentabilidad_protegida": float(val.rentabilidad_protegida),
        },
        "afp": [
            {"nombre": a.nombre, "tasa": float(a.tasa)}
            for a in afps
        ],
        "afc": [
            {"nombre": tc.nombre, "codigo": tc.codigo,
             "empleador": float(tc.afc_empleador or 0), "trabajador": float(tc.afc_trabajador or 0)}
            for tc in tipos_contrato if tc.afc_empleador is not None
        ],
        "tramos_impuesto_unico": [
            {"desde": float(t.desde), "hasta": float(t.hasta) if t.hasta is not None else None,
             "factor": float(t.factor), "monto_rebaja": float(t.monto_rebaja)}
            for t in tramos
        ],
    }


class UfManualIn(BaseModel):
    valor_uf: Optional[Decimal] = None
    valor_utm: Optional[Decimal] = None


@router.patch("/indicadores/{periodo}/uf", dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN"))])
async def corregir_uf_periodo(periodo: str, body: UfManualIn, db: AsyncSession = Depends(get_db)):
    """Corrige a mano la UF del período (la que usa Previred para convertir los
    planes de Isapre en UF), cuando la obtenida automáticamente no coincide."""
    if body.valor_uf is None and body.valor_utm is None:
        raise HTTPException(400, "Indica la UF o la UTM")
    if (body.valor_uf is not None and body.valor_uf <= 0) or (body.valor_utm is not None and body.valor_utm <= 0):
        raise HTTPException(400, "Los valores deben ser mayores que cero")
    await asegurar_indicadores(db, periodo)
    val = await obtener_valor_periodo(db, periodo)
    if val.cerrado:
        raise HTTPException(400, "El período está cerrado; no se pueden modificar los indicadores.")
    if body.valor_uf is not None:
        val.valor_uf, val.uf_verificada = body.valor_uf, True
    if body.valor_utm is not None:
        val.valor_utm, val.utm_verificada = body.valor_utm, True
        from app.services.indicadores import _recalcular_tramos
        await _recalcular_tramos(db, periodo, body.valor_utm)
    val.fuente = "MANUAL"
    await db.flush()
    return {"periodo": periodo, "uf": float(val.valor_uf), "utm": float(val.valor_utm), "fuente": val.fuente}


@router.post("/indicadores/{periodo}/refrescar", dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN", "RRHH"))])
async def refrescar_indicadores_periodo(periodo: str, db: AsyncSession = Depends(get_db)):
    """Fuerza re-fetch desde Gael Cloud y actualiza el registro en BD (sin tocar períodos cerrados)."""
    val = await obtener_valor_periodo(db, periodo)
    if val and val.cerrado:
        raise HTTPException(400, "El período está cerrado; no se pueden actualizar los indicadores.")
    await refrescar_indicadores(db, periodo)
    await verificar_uf_utm(db, periodo)
    val    = await obtener_valor_periodo(db, periodo)
    tramos = await obtener_tramos_periodo(db, periodo)
    afps_res = await db.execute(select(AFP).where(AFP.activa == True).order_by(AFP.nombre))
    afps = afps_res.scalars().all()
    tc_res = await db.execute(select(TipoContrato).order_by(TipoContrato.nombre))
    tipos_contrato = tc_res.scalars().all()
    uta = float(val.valor_utm) * 12
    return {
        "periodo": periodo, "fuente": val.fuente, "cerrado": val.cerrado,
        "uf_verificada": val.uf_verificada, "utm_verificada": val.utm_verificada,
        "indicadores": {
            "uf": float(val.valor_uf), "utm": float(val.valor_utm), "uta": round(uta),
            "sueldo_minimo": float(val.sueldo_minimo), "tope_gratif": float(val.tope_gratificacion),
            "renta_tope_afp": float(val.renta_tope_afp), "renta_tope_afc": float(val.renta_tope_afc),
            "sis": float(val.sis), "aporte_empleador_afp": float(val.aporte_empleador_afp),
            "seguro_social": float(val.seguro_social),
            "rentabilidad_protegida": float(val.rentabilidad_protegida),
        },
        "afp": [{"nombre": a.nombre, "tasa": float(a.tasa)} for a in afps],
        "afc": [{"nombre": tc.nombre, "codigo": tc.codigo,
                 "empleador": float(tc.afc_empleador or 0), "trabajador": float(tc.afc_trabajador or 0)}
                for tc in tipos_contrato if tc.afc_empleador is not None],
        "tramos_impuesto_unico": [
            {"desde": float(t.desde), "hasta": float(t.hasta) if t.hasta is not None else None,
             "factor": float(t.factor), "monto_rebaja": float(t.monto_rebaja)}
            for t in tramos
        ],
    }


@router.post("/recalcular-aportes-patronales", dependencies=[Depends(require_roles("SUPERADMIN"))])
async def recalcular_aportes_patronales(
    periodo: Optional[str] = Query(None, description="Si se omite, recalcula todos los períodos con liquidaciones"),
    db: AsyncSession = Depends(get_db),
):
    """
    Recalcula SOLO los aportes patronales (SIS, Rentabilidad Protegida,
    Seguro Social/Expectativa de Vida, aporte 0.1% AFP, Mutual) de
    liquidaciones ya emitidas, usando las tasas vigentes de cada período
    re-obtenidas desde la API de indicadores (más la tasa mutual propia de
    cada empresa). No toca sueldo, descuentos del trabajador ni el líquido a
    pagar — solo el costo empleador (columna "costos_empleador").
    """
    if periodo:
        periodos = [periodo]
    else:
        rows = await db.execute(select(Liquidacion.periodo).distinct())
        periodos = [r[0] for r in rows.all()]

    total_actualizadas = 0
    detalle = []
    for p in periodos:
        val = await obtener_valor_periodo(db, p)
        if val and val.cerrado:
            detalle.append({"periodo": p, "actualizadas": 0, "motivo": "período cerrado, se omite"})
            continue
        await refrescar_indicadores(db, p)
        val = await obtener_valor_periodo(db, p)

        liqs = (await db.execute(select(Liquidacion).where(Liquidacion.periodo == p))).scalars().all()
        ids_empresa = {liq.id_empresa for liq in liqs}
        empresas = (await db.execute(select(Empresa).where(Empresa.id.in_(ids_empresa)))).scalars().all()
        empresa_map = {e.id: e for e in empresas}
        tasa_afp_map = {a.id: a.tasa for a in (await db.execute(select(AFP))).scalars().all()}
        for liq in liqs:
            base = liq.total_imponible or Decimal("0")
            empresa = empresa_map.get(liq.id_empresa)
            tasa_mutual = empresa.tasa_mutual if empresa and empresa.tasa_mutual is not None else Decimal("0.0348")
            liq.sis_empleador = _r(base * val.sis)
            liq.seguro_social_empleador = _r(base * val.seguro_social)
            liq.rentabilidad_protegida_empleador = _r(base * val.rentabilidad_protegida)
            tasa_trab = tasa_afp_map.get(liq.id_afp)
            if tasa_trab is not None and liq.descuento_afp is not None:
                liq.aporte_empleador_afp = _r(base * (tasa_trab + val.aporte_empleador_afp)) - liq.descuento_afp
            else:
                liq.aporte_empleador_afp = _r(base * val.aporte_empleador_afp)
            liq.mutual_empleador = _r(base * tasa_mutual)
            liq.total_costo_empleador = _r(
                (liq.afc_empleador or 0) + liq.sis_empleador + liq.aporte_empleador_afp +
                liq.seguro_social_empleador + liq.rentabilidad_protegida_empleador + liq.mutual_empleador
            )
        total_actualizadas += len(liqs)
        detalle.append({"periodo": p, "actualizadas": len(liqs)})

    await db.commit()
    return {"total_actualizadas": total_actualizadas, "detalle": detalle}


@router.post("/calcular", dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN", "RRHH"))])
async def calcular_preview(req: LiquidacionPreviewRequest, db: AsyncSession = Depends(get_db)):
    """
    Calcula una liquidación sin guardarla (preview), usando los indicadores
    previsionales versionados del período en BD.
    """
    await exigir_uf_utm(db, req.periodo)
    emp      = await _get_empleado(req.id_empleado, db)
    ind      = await construir_indicadores(db, emp, req.periodo)
    contrato = await _contrato_del_periodo(emp, req.periodo, db)
    entrada  = _build_entrada(emp, req, contrato)
    res      = calcular_liquidacion(entrada, ind)

    return {
        "empleado":      {"id": emp.id, "nombre": f"{emp.nombres} {emp.apellido_paterno}", "rut": emp.rut},
        "periodo":       req.periodo,
        "indicadores":   {"uf": float(ind.uf), "utm": float(ind.utm), "tasa_afp": float(ind.tasa_afp), "sis": float(ind.sis)},
        "haberes": {
            "sueldo_base":      int(res.sueldo_base),
            "gratificacion":    int(res.gratificacion),
            "horas_extra_50":   int(res.horas_extra_50),
            "horas_extra_100":  int(res.horas_extra_100),
            "aguinaldo":        int(res.aguinaldo),
            "bono_imponible":       int(res.bono_imponible),
            "bono_imponible_glosa": res.bono_imponible_glosa,
            "total_imponible":  int(res.total_imponible),
            "colacion":         int(res.colacion),
            "movilizacion":     int(res.movilizacion),
            "viaticos":         int(res.viaticos),
            "asig_familiar":    int(res.asig_familiar),
            "otros_haberes":    int(res.otros_haberes),
            "bono_no_imponible":       int(res.bono_no_imponible),
            "bono_no_imponible_glosa": res.bono_no_imponible_glosa,
            "total_haberes":    int(res.total_haberes),
        },
        "descuentos_legales": {
            "afp":              int(res.descuento_afp),
            "salud":            int(res.descuento_salud),
            "adicional_salud":  int(res.adicional_salud),
            "afc_trabajador":    int(res.afc_trabajador),
            "base_tributaria":  int(res.base_tributaria),
            "impuesto_unico":   int(res.impuesto_unico),
            "total":            int(res.total_desc_legales),
        },
        "otros_descuentos": {
            "anticipo":  int(res.anticipo),
            "prestamo":  int(res.prestamo),
            "otros":     int(res.otros_descuentos),
            "apv":       int(res.apv),
            "total":     int(res.total_otros_desc),
        },
        "resultado": {
            "liquido_a_pagar": int(res.liquido_a_pagar),
        },
        "costos_empleador": {
            "afc_empleador":        int(res.afc_empleador),
            "sis":                  int(res.sis_empleador),
            "aporte_empleador_afp": int(res.aporte_empleador_afp),
            "seguro_social":        int(res.seguro_social_empleador),
            "rentabilidad_protegida": int(res.rentabilidad_protegida_empleador),
            "mutual":               int(res.mutual_empleador),
            "total":                int(res.total_costo_empleador),
        }
    }


@router.post("/finiquito/calcular", dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN", "RRHH"))])
async def calcular_finiquito_preview(req: FiniquitoRequest, db: AsyncSession = Depends(get_db)):
    """
    Calcula el finiquito (indemnización por años de servicio, sustitutiva de
    aviso previo y vacaciones proporcionales) para un contrato finiquitado.
    Es un cálculo de previsualización: no persiste nada.
    """
    result = await db.execute(select(Contrato).where(Contrato.id == req.id_contrato))
    contrato = result.scalar_one_or_none()
    if not contrato:
        raise HTTPException(404, "Contrato no encontrado")
    if not contrato.fecha_termino_real:
        raise HTTPException(400, "El contrato no tiene fecha de término real; finiquítalo primero")

    periodo = contrato.fecha_termino_real.strftime("%Y-%m")
    val = await obtener_valor_periodo(db, periodo)
    valor_uf = val.valor_uf if val else Decimal("40610.69")

    res = calcular_finiquito(
        sueldo_base=contrato.sueldo_bruto,
        fecha_inicio=contrato.fecha_inicio,
        fecha_termino=contrato.fecha_termino_real,
        fecha_ultimo_feriado=req.fecha_ultimo_feriado or contrato.fecha_inicio,
        valor_uf=valor_uf,
        procede_indemnizacion_anos_servicio=req.procede_indemnizacion_anos_servicio,
        procede_aviso_previo=req.procede_aviso_previo,
        dias_feriado_anual=req.dias_feriado_anual,
    )
    return {
        "id_contrato": contrato.id,
        "fecha_inicio": contrato.fecha_inicio,
        "fecha_termino": contrato.fecha_termino_real,
        "indemnizacion_anos_servicio": int(res.indemnizacion_anos_servicio),
        "indemnizacion_sustitutiva_aviso": int(res.indemnizacion_sustitutiva_aviso),
        "vacaciones_proporcionales": int(res.vacaciones_proporcionales),
        "total_finiquito": int(res.total_finiquito),
    }


@router.post("/emitir", status_code=201, response_model=LiquidacionOut, dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN", "RRHH"))])
async def emitir_liquidacion(req: LiquidacionPreviewRequest, db: AsyncSession = Depends(get_db)):
    """
    Calcula y persiste la liquidación con estado EMITIDA.
    Falla si ya existe una liquidación para ese empleado y período.
    """
    # Verificar duplicado
    dup = await db.execute(
        select(Liquidacion).where(
            Liquidacion.id_empleado == req.id_empleado,
            Liquidacion.periodo == req.periodo
        )
    )
    if dup.scalar_one_or_none():
        raise HTTPException(409, f"Ya existe liquidación para el trabajador {req.id_empleado} en período {req.periodo}")

    await _verificar_periodo_abierto(req.periodo, db)

    await exigir_uf_utm(db, req.periodo)
    emp      = await _get_empleado(req.id_empleado, db)
    ind      = await construir_indicadores(db, emp, req.periodo)
    contrato_periodo = await _contrato_del_periodo(emp, req.periodo, db)
    entrada  = _build_entrada(emp, req, contrato_periodo)
    res      = calcular_liquidacion(entrada, ind)

    # CC al momento de emitir: se prioriza el CC explícito enviado desde el
    # cálculo (el de Registro de Asistencia, que refleja dónde trabajó
    # realmente ese período — la gente puede moverse de obra en obra). Si no
    # viene, se cae al contrato vigente, y por último al perfil del empleado.
    if req.id_centro_costo:
        id_cc_emision = req.id_centro_costo
    else:
        contrato_vigente = (await db.execute(
            select(Contrato)
            .where(Contrato.id_empleado == emp.id, Contrato.estado == "vigente", Contrato.id_centro_costo.isnot(None))
            .order_by(Contrato.id.desc())
            .limit(1)
        )).scalar_one_or_none()
        id_cc_emision = contrato_vigente.id_centro_costo if contrato_vigente else emp.id_centro_costo

    liq = Liquidacion(
        id_empresa           = emp.id_empresa,
        id_empleado          = emp.id,
        periodo              = req.periodo,
        id_afp               = emp.id_afp,
        id_isapre            = emp.id_isapre,
        valor_uf             = ind.uf,
        valor_utm            = ind.utm,
        sueldo_base          = res.sueldo_base,
        gratificacion        = res.gratificacion,
        horas_extra_50       = res.horas_extra_50,
        horas_extra_100      = res.horas_extra_100,
        aguinaldo            = res.aguinaldo,
        bono_imponible       = res.bono_imponible,
        bono_imponible_glosa = res.bono_imponible_glosa or None,
        colacion             = res.colacion,
        movilizacion         = res.movilizacion,
        viaticos             = res.viaticos,
        asig_familiar        = res.asig_familiar,
        otros_haberes        = res.otros_haberes,
        bono_no_imponible       = res.bono_no_imponible,
        bono_no_imponible_glosa = res.bono_no_imponible_glosa or None,
        total_haberes        = res.total_haberes,
        descuento_afp        = res.descuento_afp,
        descuento_salud      = res.descuento_salud,
        adicional_salud      = res.adicional_salud,
        impuesto_unico       = res.impuesto_unico,
        afc_trabajador = res.afc_trabajador,
        total_desc_legales   = res.total_desc_legales,
        anticipo             = res.anticipo,
        prestamo             = res.prestamo,
        apv                  = res.apv,
        total_otros_desc     = res.total_otros_desc,
        base_tributaria      = res.base_tributaria,
        liquido_a_pagar      = res.liquido_a_pagar,
        dias_trabajados           = req.dias_trabajados,
        afc_empleador             = res.afc_empleador,
        sis_empleador             = res.sis_empleador,
        aporte_empleador_afp      = res.aporte_empleador_afp,
        seguro_social_empleador   = res.seguro_social_empleador,
        rentabilidad_protegida_empleador = res.rentabilidad_protegida_empleador,
        mutual_empleador          = res.mutual_empleador,
        total_costo_empleador     = res.total_costo_empleador,
        estado                    = "EMITIDA",
        observacion          = req.observacion,
        id_centro_costo           = id_cc_emision,
    )
    db.add(liq)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, f"Ya existe liquidación para el trabajador {req.id_empleado} en período {req.periodo}")
    await db.refresh(liq)
    return liq


@router.get("/periodo/{periodo}", response_model=List[LiquidacionOut])
async def listar_por_periodo(
    periodo: str,
    id_empresa: Optional[int] = None,
    db: AsyncSession = Depends(get_db)
):
    """Lista todas las liquidaciones de un período (YYYY-MM), enriquecidas con nombre del empleado y CC."""
    q = select(Liquidacion).options(selectinload(Liquidacion.centro_costo)).where(Liquidacion.periodo == periodo)
    if id_empresa:
        q = q.where(Liquidacion.id_empresa == id_empresa)
    result = await db.execute(q.order_by(Liquidacion.id_empleado))
    liquidaciones = result.scalars().all()

    # Enriquecer con nombres y centro de costo (el CC se toma de la foto guardada
    # en la liquidación al momento de emitirla, no del CC actual del empleado —
    # así reasignar a alguien de CC no altera liquidaciones ya emitidas)
    if liquidaciones:
        ids = [l.id_empleado for l in liquidaciones]
        emp_res = await db.execute(
            select(Empleado).options(selectinload(Empleado.centro_costo)).where(Empleado.id.in_(ids))
        )
        empleados = emp_res.scalars().all()
        emp_map = {e.id: f"{e.nombres} {e.apellido_paterno}" for e in empleados}
        rut_map = {e.id: e.rut for e in empleados}
        cc_map = {e.id: e.centro_costo for e in empleados}
        out = []
        for liq in liquidaciones:
            d = {c.key: getattr(liq, c.key) for c in liq.__table__.columns}
            d["nombre_empleado"] = emp_map.get(liq.id_empleado, f"Trabajador #{liq.id_empleado}")
            d["rut_empleado"] = rut_map.get(liq.id_empleado)
            cc = liq.centro_costo or cc_map.get(liq.id_empleado)
            d["cc_codigo"] = cc.codigo if cc else None
            d["cc_nombre"] = cc.nombre if cc else None
            out.append(d)
        return out
    return []


async def _liquidaciones_y_empleados(periodo: str, id_empresa: int, db: AsyncSession):
    q = select(Liquidacion).where(Liquidacion.periodo == periodo, Liquidacion.id_empresa == id_empresa)
    result = await db.execute(q.order_by(Liquidacion.id_empleado))
    liquidaciones = result.scalars().all()
    if not liquidaciones:
        raise HTTPException(404, f"No hay liquidaciones para la empresa {id_empresa} en el período {periodo}")

    ids_empleado = [liq.id_empleado for liq in liquidaciones]
    result = await db.execute(
        select(Empleado)
        .options(selectinload(Empleado.afp_rel), selectinload(Empleado.isapre_rel))
        .where(Empleado.id.in_(ids_empleado))
    )
    empleados_por_id = {emp.id: emp for emp in result.scalars().all()}
    return liquidaciones, empleados_por_id


# ── Resumen de descuentos y aportes (por CC/trabajador y por institución) ──────

class ResumenTrabajadorOut(BaseModel):
    id_liquidacion: int
    cc_codigo: Optional[str] = None
    cc_nombre: Optional[str] = None
    nombre_empleado: str
    afp_nombre: Optional[str] = None
    isapre_nombre: Optional[str] = None
    descuento_afp: Decimal
    descuento_salud: Decimal
    adicional_salud: Decimal
    afc_trabajador: Decimal
    impuesto_unico: Decimal
    total_desc_legales: Decimal
    afc_empleador: Decimal
    sis_empleador: Decimal
    aporte_empleador_afp: Decimal
    seguro_social_empleador: Decimal
    rentabilidad_protegida_empleador: Decimal
    mutual_empleador: Decimal
    apv: Decimal
    total_aportes_patronales: Decimal
    liquido_a_pagar: Decimal


class ResumenInstitucionOut(BaseModel):
    cc_codigo: Optional[str] = None
    cc_nombre: Optional[str] = None
    tipo: str            # AFP | SALUD | AFC | SII
    institucion: str
    monto: Decimal


class ResumenDescuentosOut(BaseModel):
    por_trabajador: List[ResumenTrabajadorOut]
    por_institucion: List[ResumenInstitucionOut]


@router.get("/periodo/{periodo}/resumen-descuentos", response_model=ResumenDescuentosOut)
async def resumen_descuentos(
    periodo: str,
    id_empresa: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
):
    """
    Desglose de descuentos legales (AFP/Salud/AFC/Impuesto Único) y aportes
    patronales por CC y trabajador, más un resumen agrupado por CC e
    institución (AFP/Isapre/AFC/SII) para hacer los pagos previsionales.
    """
    q = select(Liquidacion).options(selectinload(Liquidacion.centro_costo)).where(Liquidacion.periodo == periodo)
    if id_empresa:
        q = q.where(Liquidacion.id_empresa == id_empresa)
    liquidaciones = (await db.execute(q.order_by(Liquidacion.id_empleado))).scalars().all()

    if not liquidaciones:
        return ResumenDescuentosOut(por_trabajador=[], por_institucion=[])

    ids_empleado = [liq.id_empleado for liq in liquidaciones]
    empleados = (await db.execute(
        select(Empleado)
        .options(selectinload(Empleado.centro_costo), selectinload(Empleado.afp_rel), selectinload(Empleado.isapre_rel))
        .where(Empleado.id.in_(ids_empleado))
    )).scalars().all()
    emp_map = {e.id: e for e in empleados}

    ids_empresa = {liq.id_empresa for liq in liquidaciones}
    empresas = (await db.execute(select(Empresa).where(Empresa.id.in_(ids_empresa)))).scalars().all()
    empresa_map = {e.id: e for e in empresas}

    por_trabajador: List[ResumenTrabajadorOut] = []
    inst_totales: dict[tuple, Decimal] = {}

    def _sumar(cc_codigo, cc_nombre, tipo, institucion, monto):
        if not monto:
            return
        clave = (cc_codigo, tipo, institucion)
        if clave not in inst_totales:
            inst_totales[clave] = {"cc_codigo": cc_codigo, "cc_nombre": cc_nombre, "tipo": tipo, "institucion": institucion, "monto": Decimal("0")}
        inst_totales[clave]["monto"] += monto

    for liq in liquidaciones:
        emp = emp_map.get(liq.id_empleado)
        cc = liq.centro_costo or (emp.centro_costo if emp else None)
        cc_codigo = cc.codigo if cc else None
        cc_nombre = cc.nombre if cc else None
        afp_nombre = emp.afp_rel.nombre if emp and emp.afp_rel else None
        isapre_nombre = emp.isapre_rel.nombre if emp and emp.isapre_rel else None
        nombre_empleado = f"{emp.nombres} {emp.apellido_paterno}" if emp else f"Trabajador #{liq.id_empleado}"
        empresa = empresa_map.get(liq.id_empresa)
        mutualidad_nombre = (empresa.mutualidad if empresa and empresa.mutualidad else None) or "Mutualidad sin definir"

        total_aportes = (liq.afc_empleador or 0) + (liq.sis_empleador or 0) + (liq.aporte_empleador_afp or 0) + (liq.seguro_social_empleador or 0) + (liq.rentabilidad_protegida_empleador or 0) + (liq.mutual_empleador or 0)

        por_trabajador.append(ResumenTrabajadorOut(
            id_liquidacion=liq.id, cc_codigo=cc_codigo, cc_nombre=cc_nombre, nombre_empleado=nombre_empleado,
            afp_nombre=afp_nombre, isapre_nombre=isapre_nombre,
            descuento_afp=liq.descuento_afp, descuento_salud=liq.descuento_salud, adicional_salud=liq.adicional_salud,
            afc_trabajador=liq.afc_trabajador, impuesto_unico=liq.impuesto_unico, total_desc_legales=liq.total_desc_legales,
            afc_empleador=liq.afc_empleador, sis_empleador=liq.sis_empleador, aporte_empleador_afp=liq.aporte_empleador_afp,
            seguro_social_empleador=liq.seguro_social_empleador, rentabilidad_protegida_empleador=liq.rentabilidad_protegida_empleador,
            mutual_empleador=liq.mutual_empleador,
            apv=liq.apv,
            total_aportes_patronales=total_aportes,
            liquido_a_pagar=liq.liquido_a_pagar,
        ))

        # AFP: cotización del trabajador (11,x%) + aporte patronal 0,1%. SIS,
        # Seguro Social (Expectativa de Vida) y Rentabilidad Protegida se
        # enteran vía Previred pero a un fondo colectivo único (no por AFP),
        # por eso Previred los reporta en una línea "Seguro Social" aparte.
        # En Previred la AFC se entera junto con la AFP del trabajador.
        afp_label = afp_nombre or "Sin AFP"
        _sumar(cc_codigo, cc_nombre, "AFP", f"{afp_label}|1|{afp_label}", liq.descuento_afp or 0)
        _sumar(cc_codigo, cc_nombre, "AFP", f"{afp_label}|2|Aporte Empleador AFP", liq.aporte_empleador_afp or 0)
        _sumar(cc_codigo, cc_nombre, "AFP", f"{afp_label}|3|AFC Trabajador", liq.afc_trabajador or 0)
        _sumar(cc_codigo, cc_nombre, "AFP", f"{afp_label}|4|AFC Empleador", liq.afc_empleador or 0)
        monto_seg_social = (liq.sis_empleador or 0) + (liq.seguro_social_empleador or 0) + (liq.rentabilidad_protegida_empleador or 0)
        _sumar(cc_codigo, cc_nombre, "SEGURO_SOCIAL", "Seguro Social", monto_seg_social)
        monto_salud = (liq.descuento_salud or 0) + (liq.adicional_salud or 0)
        _sumar(cc_codigo, cc_nombre, "SALUD", isapre_nombre or "Sin Isapre/Fonasa", monto_salud)
        # APV: Ahorro Previsional Voluntario del trabajador, se deposita en su
        # AFP (o en la institución que tenga registrada, ej. banco/seguros)
        if liq.apv:
            apv_institucion = (emp.apv_institucion if emp and emp.apv_institucion else None) or afp_nombre or "APV"
            if afp_nombre and apv_institucion.strip().lower() in (afp_nombre.lower(), f"afp {afp_nombre.lower()}"):
                # APV en la misma AFP: Previred lo incluye en el total de esa AFP.
                _sumar(cc_codigo, cc_nombre, "AFP", f"{afp_label}|5|APV", liq.apv)
            else:
                _sumar(cc_codigo, cc_nombre, "APV", apv_institucion, liq.apv)
        _sumar(cc_codigo, cc_nombre, "SII", "Impuesto Único (SII)", liq.impuesto_unico)
        # Mutual: seguro de accidentes del trabajo, se paga aparte a la Mutualidad afiliada de la empresa
        _sumar(cc_codigo, cc_nombre, "MUTUAL", mutualidad_nombre, liq.mutual_empleador)

    por_institucion = [
        ResumenInstitucionOut(**{**v, "institucion": v["institucion"].split("|")[-1]}) for v in sorted(
            inst_totales.values(), key=lambda v: (v["cc_codigo"] or "", v["tipo"], v["institucion"])
        )
    ]
    return ResumenDescuentosOut(por_trabajador=por_trabajador, por_institucion=por_institucion)


@router.get("/periodo/{periodo}/export/previred")
async def exportar_previred(periodo: str, id_empresa: int, db: AsyncSession = Depends(get_db)):
    liquidaciones, empleados_por_id = await _liquidaciones_y_empleados(periodo, id_empresa, db)
    empresa = await db.get(Empresa, id_empresa)

    # Movimientos de personal del período según el Registro de Asistencia:
    # tramos de días seguidos de Licencia (3), Permiso sin goce (4) o Ausencia
    # (11); los días inhábiles (ROJO) intermedios no cortan el tramo. Para
    # licencias se calcula la RIMA (imponible del mes anterior / 30 × días).
    year, month = int(periodo[:4]), int(periodo[5:7])
    ids = [l.id_empleado for l in liquidaciones]
    filas = (await db.execute(
        select(RegistroAsistencia).where(RegistroAsistencia.periodo == periodo, RegistroAsistencia.id_empleado.in_(ids))
    )).scalars().all()
    estados: dict[int, dict[int, str]] = {}
    for f in filas:
        estados.setdefault(f.id_empleado, {})[f.dia] = f.estado
    COD_MOV = {"LICENCIA": "3", "ACCIDENTE": "6", "PERMISO": "4", "AUSENTE": "11"}
    tramos: dict[int, list[dict]] = {}
    for emp_id, por_dia in estados.items():
        actual = None
        for d in sorted(por_dia):
            est = por_dia[d]
            if est in COD_MOV:
                if actual and actual["estado"] == est:
                    actual["hasta"], actual["dias"] = d, actual["dias"] + 1
                else:
                    actual = {"estado": est, "desde": d, "hasta": d, "dias": 1}
                    tramos.setdefault(emp_id, []).append(actual)
            elif est != "ROJO":
                actual = None
    con_licencia = [e for e, ts in tramos.items() if any(t["estado"] in ("LICENCIA", "ACCIDENTE") for t in ts)]
    ant = {l.id_empleado: l.total_imponible for l in (await db.execute(
        select(Liquidacion).where(Liquidacion.periodo == _periodo_anterior(periodo), Liquidacion.id_empleado.in_(con_licencia)))
    ).scalars().all()} if con_licencia else {}
    movimientos = {
        emp_id: [{
            "codigo": COD_MOV[t["estado"]],
            "desde": date(year, month, t["desde"]), "hasta": date(year, month, t["hasta"]),
            "rima": int(round(float(ant.get(emp_id) or 0) / 30 * (t["hasta"] - t["desde"] + 1))) if t["estado"] in ("LICENCIA", "ACCIDENTE") else 0,
        } for t in ts]
        for emp_id, ts in tramos.items()
    }

    try:
        contenido = generar_csv_previred(liquidaciones, empleados_por_id, empresa=empresa, movimientos=movimientos)
    except ValueError as e:
        raise HTTPException(422, str(e))
    return Response(
        content=contenido,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="previred_{periodo.replace("-", "")}.csv"'},
    )


@router.get("/periodo/{periodo}/export/libro-remuneraciones")
async def exportar_libro_remuneraciones(periodo: str, id_empresa: int, db: AsyncSession = Depends(get_db)):
    liquidaciones, empleados_por_id = await _liquidaciones_y_empleados(periodo, id_empresa, db)
    result = await db.execute(select(Empresa).where(Empresa.id == id_empresa))
    empresa = result.scalar_one_or_none()
    if not empresa:
        raise HTTPException(404, "Empresa no encontrada")

    try:
        contenido = generar_csv_libro_remuneraciones(liquidaciones, empleados_por_id)
    except ValueError as e:
        raise HTTPException(422, str(e))
    return Response(
        content=contenido,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{nombre_archivo(empresa.rut, periodo)}"'},
    )


@router.get("/empleado/{id_empleado}", response_model=List[LiquidacionOut])
async def listar_por_empleado(id_empleado: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(Liquidacion)
        .where(Liquidacion.id_empleado == id_empleado)
        .order_by(Liquidacion.periodo.desc())
    )
    return result.scalars().all()


@router.get("/{id}", response_model=LiquidacionOut)
async def obtener_liquidacion(id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Liquidacion).where(Liquidacion.id == id))
    liq = result.scalar_one_or_none()
    if not liq:
        raise HTTPException(404, "Liquidación no encontrada")
    emp_res = await db.execute(select(Empleado).where(Empleado.id == liq.id_empleado))
    emp = emp_res.scalar_one_or_none()
    d = {c.key: getattr(liq, c.key) for c in liq.__table__.columns}
    d["nombre_empleado"] = f"{emp.nombres} {emp.apellido_paterno}" if emp else f"Empleado #{liq.id_empleado}"
    return d


@router.get("/{id}/word")
async def descargar_liquidacion_word(id: int, db: AsyncSession = Depends(get_db)):
    """Genera y descarga la liquidación en formato Word (.docx)."""
    result = await db.execute(select(Liquidacion).where(Liquidacion.id == id))
    liq = result.scalar_one_or_none()
    if not liq:
        raise HTTPException(404, "Liquidación no encontrada")

    emp = await db.execute(
        select(Empleado)
        .options(selectinload(Empleado.afp_rel), selectinload(Empleado.isapre_rel),
                 selectinload(Empleado.cargo), selectinload(Empleado.centro_costo))
        .where(Empleado.id == liq.id_empleado)
    )
    empleado = emp.scalar_one_or_none()
    if not empleado:
        raise HTTPException(404, "Trabajador no encontrado")

    empresa_res = await db.execute(select(Empresa).where(Empresa.id == liq.id_empresa))
    empresa = empresa_res.scalar_one_or_none()

    # Contrato vigente para fecha_ingreso
    contrato_res = await db.execute(
        select(Contrato)
        .where(Contrato.id_empleado == empleado.id)
        .order_by(Contrato.fecha_inicio.desc())
        .limit(1)
    )
    contrato = contrato_res.scalar_one_or_none()

    afp_nombre    = empleado.afp_rel.nombre      if empleado.afp_rel      else "—"
    isapre_nombre = empleado.isapre_rel.nombre   if empleado.isapre_rel   else "—"
    cargo_nombre  = empleado.cargo.nombre         if empleado.cargo         else "—"
    cc_codigo     = empleado.centro_costo.codigo  if empleado.centro_costo  else "—"
    fecha_ingreso = contrato.fecha_inicio if contrato else empleado.fecha_ingreso

    # Obtener logo: base64 data URL o HTTP URL
    logo_bytes: bytes | None = None
    if empresa and empresa.logo_url:
        try:
            if empresa.logo_url.startswith("data:"):
                import base64 as _b64
                _, b64data = empresa.logo_url.split(",", 1)
                logo_bytes = _b64.b64decode(b64data)
            else:
                import httpx
                async with httpx.AsyncClient(timeout=5) as client:
                    r = await client.get(empresa.logo_url)
                    if r.status_code == 200:
                        logo_bytes = r.content
        except Exception as logo_err:
            log.warning("No se pudo obtener el logo: %s", logo_err)

    try:
        docx_bytes = generar_liquidacion_docx(
            empresa=empresa,
            empleado=empleado,
            liquidacion=liq,
            afp_nombre=afp_nombre,
            isapre_nombre=isapre_nombre,
            cargo_nombre=cargo_nombre,
            centro_costo_codigo=cc_codigo,
            fecha_ingreso=fecha_ingreso,
            logo_bytes=logo_bytes,
        )
    except Exception as e:
        log.exception("Error generando Word para liquidacion %s: %s", id, e)
        raise HTTPException(500, f"Error al generar el documento Word: {e}")

    apellidos = f"{empleado.apellido_paterno}".replace(" ", "_")
    filename = f"liquidacion_{liq.periodo}_{apellidos}.docx"
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/{id}/comprobante-efectivo/word")
async def descargar_comprobante_efectivo(id: int, db: AsyncSession = Depends(get_db)):
    """Declaración de pago en efectivo (por solicitud del trabajador), lista para firmar."""
    result = await db.execute(select(Liquidacion).where(Liquidacion.id == id))
    liq = result.scalar_one_or_none()
    if not liq:
        raise HTTPException(404, "Liquidación no encontrada")

    emp_res = await db.execute(select(Empleado).where(Empleado.id == liq.id_empleado))
    empleado = emp_res.scalar_one_or_none()
    if not empleado:
        raise HTTPException(404, "Trabajador no encontrado")

    empresa_res = await db.execute(select(Empresa).where(Empresa.id == liq.id_empresa))
    empresa = empresa_res.scalar_one_or_none()
    if not empresa:
        raise HTTPException(404, "Empresa no encontrada")

    logo_bytes: bytes | None = None
    if empresa.logo_url:
        try:
            if empresa.logo_url.startswith("data:"):
                import base64 as _b64
                _, b64data = empresa.logo_url.split(",", 1)
                logo_bytes = _b64.b64decode(b64data)
            else:
                import httpx
                async with httpx.AsyncClient(timeout=5) as client:
                    r = await client.get(empresa.logo_url)
                    if r.status_code == 200:
                        logo_bytes = r.content
        except Exception as logo_err:
            log.warning("No se pudo obtener el logo para comprobante: %s", logo_err)

    try:
        docx_bytes = generar_comprobante_efectivo_docx(
            empresa=empresa, empleado=empleado, liquidacion=liq,
            fecha_declaracion=_primer_dia_habil_mes_siguiente(liq.periodo), logo_bytes=logo_bytes,
        )
    except Exception as e:
        log.exception("Error generando comprobante de efectivo para liquidacion %s: %s", id, e)
        raise HTTPException(500, f"Error al generar el comprobante: {e}")

    apellidos = f"{empleado.apellido_paterno}".replace(" ", "_")
    filename = f"Comprobante_{apellidos}_{liq.periodo}.docx"
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/periodo/{periodo}/cc/{cc_id}/word")
async def descargar_cc_word(periodo: str, cc_id: int, db: AsyncSession = Depends(get_db)):
    """Genera un único Word con todas las liquidaciones del CC para el período dado."""
    # Cargar liquidaciones del CC en el período
    liqs_res = await db.execute(
        select(Liquidacion)
        .where(Liquidacion.periodo == periodo, Liquidacion.id_centro_costo == cc_id)
        .order_by(Liquidacion.id)
    )
    liqs = liqs_res.scalars().all()
    if not liqs:
        raise HTTPException(404, "No hay liquidaciones para este CC y período")

    # Empresa (tomar de la primera)
    empresa_res = await db.execute(select(Empresa).where(Empresa.id == liqs[0].id_empresa))
    empresa = empresa_res.scalar_one_or_none()

    # Logo (igual que el endpoint individual)
    logo_bytes: bytes | None = None
    if empresa and empresa.logo_url:
        try:
            if empresa.logo_url.startswith("data:"):
                import base64 as _b64
                _, b64data = empresa.logo_url.split(",", 1)
                logo_bytes = _b64.b64decode(b64data)
            else:
                import httpx
                async with httpx.AsyncClient(timeout=5) as client:
                    r = await client.get(empresa.logo_url)
                    if r.status_code == 200:
                        logo_bytes = r.content
        except Exception as logo_err:
            log.warning("No se pudo obtener el logo CC word: %s", logo_err)

    # Cargar empleados y datos auxiliares
    emp_ids = list({liq.id_empleado for liq in liqs})
    emps_res = await db.execute(
        select(Empleado)
        .options(selectinload(Empleado.afp_rel), selectinload(Empleado.isapre_rel),
                 selectinload(Empleado.cargo), selectinload(Empleado.centro_costo))
        .where(Empleado.id.in_(emp_ids))
    )
    emps_by_id = {e.id: e for e in emps_res.scalars().all()}

    contratos_res = await db.execute(
        select(Contrato)
        .where(Contrato.id_empleado.in_(emp_ids))
        .order_by(Contrato.fecha_inicio.desc())
    )
    contratos_all = contratos_res.scalars().all()
    contrato_by_emp: dict[int, Contrato] = {}
    for c in contratos_all:
        if c.id_empleado not in contrato_by_emp:
            contrato_by_emp[c.id_empleado] = c

    liquidaciones_data = []
    for liq in liqs:
        emp = emps_by_id.get(liq.id_empleado)
        if not emp:
            continue
        contrato = contrato_by_emp.get(emp.id)
        afp_nombre    = emp.afp_rel.nombre     if emp.afp_rel     else "—"
        isapre_nombre = emp.isapre_rel.nombre  if emp.isapre_rel  else "—"
        cargo_nombre  = emp.cargo.nombre        if emp.cargo        else "—"
        cc_codigo     = emp.centro_costo.codigo if emp.centro_costo else "—"
        fecha_ingreso = contrato.fecha_inicio if contrato else emp.fecha_ingreso
        liquidaciones_data.append((
            empresa, emp, liq, afp_nombre, isapre_nombre,
            cargo_nombre, cc_codigo, fecha_ingreso, logo_bytes
        ))

    try:
        docx_bytes = generar_cc_docx(liquidaciones_data)
    except Exception as e:
        log.exception("Error generando Word CC %s periodo %s: %s", cc_id, periodo, e)
        raise HTTPException(500, f"Error al generar el documento Word: {e}")

    filename = f"liquidaciones_{periodo}_CC{cc_id}.docx"
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.patch("/{id}/pagar", response_model=LiquidacionOut,
              dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN", "RRHH"))])
async def marcar_pagada(id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Liquidacion).where(Liquidacion.id == id))
    liq = result.scalar_one_or_none()
    if not liq:
        raise HTTPException(404, "Liquidación no encontrada")
    if liq.estado != "EMITIDA":
        raise HTTPException(400, f"Solo se pueden pagar liquidaciones EMITIDAS (estado actual: {liq.estado})")
    await _verificar_periodo_abierto(liq.periodo, db)
    liq.estado = "PAGADA"
    return liq


@router.post("/{id}/recalcular", response_model=LiquidacionOut,
             dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN", "RRHH"))])
async def recalcular_liquidacion(id: int, db: AsyncSession = Depends(get_db)):
    """Recalcula una liquidación EMITIDA con los indicadores actuales del período
    (ej. UF corregida), el contrato vigente en el período y los días del Registro
    de Asistencia, conservando los montos ingresados (horas extra, bonos,
    anticipos, etc.). Evita tener que eliminarla y emitirla de nuevo."""
    liq = await db.get(Liquidacion, id)
    if not liq:
        raise HTTPException(404, "Liquidación no encontrada")
    if liq.estado != "EMITIDA":
        raise HTTPException(400, f"Solo se pueden recalcular liquidaciones EMITIDAS (estado actual: {liq.estado})")
    await _verificar_periodo_abierto(liq.periodo, db)

    # Días trabajados según el Registro de Asistencia (Ausente y Licencia no cuentan)
    dias = liq.dias_trabajados or 30
    filas = (await db.execute(
        select(RegistroAsistencia.estado)
        .where(RegistroAsistencia.periodo == liq.periodo, RegistroAsistencia.id_empleado == liq.id_empleado)
    )).scalars().all()
    if filas:
        dias = max(0, 30 - sum(1 for e in filas if e in ("AUSENTE", "LICENCIA", "ACCIDENTE", "PERMISO")))
    factor = Decimal(dias) / Decimal(liq.dias_trabajados) if liq.dias_trabajados else Decimal(1)
    prop = lambda v: (Decimal(v or 0) * factor).quantize(Decimal("1"))

    otros_desc = Decimal(liq.total_otros_desc or 0) - Decimal(liq.anticipo or 0) - Decimal(liq.prestamo or 0) - Decimal(liq.apv or 0)
    req = LiquidacionPreviewRequest(
        id_empleado=liq.id_empleado, periodo=liq.periodo, dias_trabajados=dias,
        horas_extra_50=liq.horas_extra_50 or 0, horas_extra_100=liq.horas_extra_100 or 0,
        aguinaldo=liq.aguinaldo or 0,
        bono_imponible=liq.bono_imponible or 0, bono_imponible_glosa=liq.bono_imponible_glosa,
        colacion=prop(liq.colacion), movilizacion=prop(liq.movilizacion), viaticos=prop(liq.viaticos),
        asig_familiar=liq.asig_familiar or 0, otros_haberes=liq.otros_haberes or 0,
        bono_no_imponible=liq.bono_no_imponible or 0, bono_no_imponible_glosa=liq.bono_no_imponible_glosa,
        anticipo=liq.anticipo or 0, prestamo=liq.prestamo or 0, otros_descuentos=max(Decimal(0), otros_desc),
        observacion=liq.observacion,
    )
    await exigir_uf_utm(db, liq.periodo)
    emp = await _get_empleado(liq.id_empleado, db)
    ind = await construir_indicadores(db, emp, liq.periodo)
    contrato_periodo = await _contrato_del_periodo(emp, liq.periodo, db)
    res = calcular_liquidacion(_build_entrada(emp, req, contrato_periodo), ind)

    liq.valor_uf, liq.valor_utm = ind.uf, ind.utm
    liq.dias_trabajados = dias
    for campo in (
        "sueldo_base", "gratificacion", "horas_extra_50", "horas_extra_100", "aguinaldo",
        "bono_imponible", "colacion", "movilizacion", "viaticos", "asig_familiar", "otros_haberes",
        "bono_no_imponible", "total_haberes", "descuento_afp", "descuento_salud", "adicional_salud",
        "impuesto_unico", "afc_trabajador", "total_desc_legales", "anticipo", "prestamo", "apv",
        "total_otros_desc", "base_tributaria", "liquido_a_pagar", "afc_empleador", "sis_empleador",
        "aporte_empleador_afp", "seguro_social_empleador", "rentabilidad_protegida_empleador",
        "mutual_empleador", "total_costo_empleador",
    ):
        setattr(liq, campo, getattr(res, campo))
    await db.flush()
    await db.refresh(liq)
    return liq


@router.delete("/{id}", status_code=204,
               dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN"))])
async def eliminar_liquidacion(id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Liquidacion).where(Liquidacion.id == id))
    liq = result.scalar_one_or_none()
    if not liq:
        raise HTTPException(404, "Liquidación no encontrada")
    if liq.estado == "PAGADA":
        raise HTTPException(400, "No se puede eliminar una liquidación ya PAGADA")
    await _verificar_periodo_abierto(liq.periodo, db)
    await db.delete(liq)


@router.post("/periodo/{periodo}/cerrar", dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN"))])
async def cerrar_periodo(periodo: str, db: AsyncSession = Depends(get_db)):
    """Cierra un período: bloquea nuevas emisiones y pagos de liquidaciones para ese YYYY-MM."""
    await asegurar_indicadores(db, periodo)
    result = await db.execute(select(ValorUfUtm).where(ValorUfUtm.periodo == periodo))
    val = result.scalar_one_or_none()
    val.cerrado = True
    return {"periodo": periodo, "cerrado": True}


@router.post("/periodo/{periodo}/reabrir", dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN"))])
async def reabrir_periodo(periodo: str, db: AsyncSession = Depends(get_db)):
    """Reabre un período previamente cerrado."""
    result = await db.execute(select(ValorUfUtm).where(ValorUfUtm.periodo == periodo))
    val = result.scalar_one_or_none()
    if not val:
        raise HTTPException(404, f"Período {periodo} no encontrado")
    val.cerrado = False
    return {"periodo": periodo, "cerrado": False}


# ── Registro de Asistencia ────────────────────────────────────────────────

class AsistenciaCeldaIn(BaseModel):
    id_empleado: int
    dia: int
    estado: str   # VERDE | ROJO | AUSENTE

@router.get("/asistencia/{periodo}")
async def get_asistencia(
    periodo: str,
    centro_costo_id: Optional[int] = Query(None),
    id_empresa: Optional[int] = Query(None),
    db: AsyncSession = Depends(get_db)
):
    """
    Retorna el registro de asistencia del período para los empleados del centro de costo.
    Si no existen registros, los inicializa automáticamente (verde=hábil, rojo=fin de semana/feriado).
    """
    year, month = int(periodo[:4]), int(periodo[5:7])
    dias_en_mes = calendar.monthrange(year, month)[1]
    fin_periodo = date(year, month, dias_en_mes)

    liq_cc_sub = None
    if centro_costo_id:
        liq_cc_sub = (
            select(Liquidacion.id_empleado)
            .where(Liquidacion.periodo == periodo, Liquidacion.id_centro_costo == centro_costo_id)
        )

    # Empleados del centro de costo (activos, filtrados por empresa). Un
    # empleado desactivado después de liquidarlo en este período/CC igual
    # debe seguir apareciendo aquí.
    q = select(Empleado).where(
        or_(Empleado.activo == True, Empleado.id.in_(liq_cc_sub)) if liq_cc_sub is not None else Empleado.activo == True
    )
    if id_empresa:
        q = q.where(Empleado.id_empresa == id_empresa)
    if centro_costo_id:
        # Incluye solo a quien tiene un contrato vigente real con este CC
        # dentro del período (no su CC de perfil: ese se actualiza con cada
        # contrato nuevo, aunque haya un vacío entre un contrato finiquitado
        # y el siguiente, y hacía aparecer a trabajadores en meses donde no
        # tenían ningún contrato activo). También se incluye a quien ya
        # tiene una liquidación emitida en este período/CC: un contrato
        # finiquitado después no debe hacerlo desaparecer de la asistencia
        # de un período ya liquidado.
        contrato_cc_sub = (
            select(Contrato.id_empleado)
            .where(
                Contrato.id_centro_costo == centro_costo_id,
                Contrato.fecha_inicio <= fin_periodo,
                or_(
                    Contrato.fecha_termino_real.is_(None),
                    Contrato.fecha_termino_real >= date(year, month, 1),
                ),
            )
        )
        q = q.where(
            or_(
                Empleado.id.in_(contrato_cc_sub),
                Empleado.id.in_(liq_cc_sub),
            )
        )
    q = q.order_by(Empleado.apellido_paterno, Empleado.nombres)
    emps = (await db.execute(q)).scalars().all()

    if not emps:
        return {"dias": dias_en_mes, "empleados": [], "tipo_dia": []}

    emp_ids = [e.id for e in emps]

    # Registros existentes
    rows = (await db.execute(
        select(RegistroAsistencia)
        .where(RegistroAsistencia.periodo == periodo)
        .where(RegistroAsistencia.id_empleado.in_(emp_ids))
    )).scalars().all()

    existentes = {(r.id_empleado, r.dia): r.estado for r in rows}

    # Si faltan registros, inicializar
    nuevos = []
    for emp in emps:
        for d in range(1, dias_en_mes + 1):
            if (emp.id, d) not in existentes:
                dt = date(year, month, d)
                estado = "VERDE" if es_habil(dt) else "ROJO"
                reg = RegistroAsistencia(periodo=periodo, id_empleado=emp.id, dia=d, estado=estado)
                db.add(reg)
                nuevos.append(reg)
                existentes[(emp.id, d)] = estado
    if nuevos:
        await db.flush()

    # Tipo de día para colorear columnas (independiente de empleado)
    tipo_dia = []
    for d in range(1, dias_en_mes + 1):
        dt = date(year, month, d)
        tipo_dia.append("HABIL" if es_habil(dt) else "INHABIL")

    # Contrato vigente en el período por empleado (para sueldo base y horas
    # semanales). No solo "estado == vigente": un contrato finiquitado
    # dentro del propio período (ej. finiquito el 28 del mes) igual debe
    # aportar sus datos para la liquidación de ese mes.
    contratos_q = await db.execute(
        select(Contrato)
        .where(Contrato.id_empleado.in_(emp_ids))
        .where(Contrato.fecha_inicio <= fin_periodo)
        .where(
            or_(
                Contrato.fecha_termino_real.is_(None),
                Contrato.fecha_termino_real >= date(year, month, 1),
            )
        )
        .order_by(Contrato.fecha_inicio.desc())
    )
    contratos_all = contratos_q.scalars().all()
    contrato_por_emp = {}
    for c in contratos_all:
        if c.id_empleado not in contrato_por_emp:
            contrato_por_emp[c.id_empleado] = c

    return {
        "dias": dias_en_mes,
        "tipo_dia": tipo_dia,
        "empleados": [
            {
                "id": e.id,
                "nombre": f"{e.nombres} {e.apellido_paterno}",
                "sueldo_base":    float(contrato_por_emp[e.id].sueldo_bruto    or 0) if e.id in contrato_por_emp else 0,
                "horas_semanales": int(contrato_por_emp[e.id].horas_semanales or 42) if e.id in contrato_por_emp else 42,
                "colacion":       float(e.colacion or 0),
                "movilizacion":   float(e.movilizacion or 0),
                "asistencia": [existentes.get((e.id, d), "VERDE") for d in range(1, dias_en_mes + 1)]
            }
            for e in emps
        ]
    }


@router.patch("/asistencia/{periodo}/celda", dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN", "RRHH"))])
async def patch_asistencia_celda(periodo: str, body: AsistenciaCeldaIn, db: AsyncSession = Depends(get_db)):
    """Actualiza el estado de una celda de asistencia."""
    if body.estado not in ("VERDE", "ROJO", "AUSENTE", "LICENCIA", "ACCIDENTE", "PERMISO", "PERMISO_CG"):
        raise HTTPException(400, "estado de asistencia no válido")
    row = (await db.execute(
        select(RegistroAsistencia)
        .where(RegistroAsistencia.periodo == periodo)
        .where(RegistroAsistencia.id_empleado == body.id_empleado)
        .where(RegistroAsistencia.dia == body.dia)
    )).scalar_one_or_none()
    if row:
        row.estado = body.estado
    else:
        db.add(RegistroAsistencia(periodo=periodo, id_empleado=body.id_empleado, dia=body.dia, estado=body.estado))
    return {"ok": True}


@router.get("/periodo/{periodo}/licencias")
async def get_licencias_periodo(periodo: str, id_empresa: Optional[int] = Query(None), db: AsyncSession = Depends(get_db)):
    """
    Trabajadores con días marcados LICENCIA en el Registro de Asistencia de
    este período, con el rango de fechas y la RIMA (Renta Imponible del Mes
    Anterior al inicio de la licencia) para completar manualmente los campos
    correspondientes en Previred. No genera ni modifica el archivo Previred:
    el código de movimiento y dónde va la RIMA en el formato de 105 campos
    no están confirmados con una fuente oficial, así que por ahora solo se
    muestra el dato para que se declare a mano.
    """
    year, month = int(periodo[:4]), int(periodo[5:7])
    dias_en_mes = calendar.monthrange(year, month)[1]

    q = (
        select(RegistroAsistencia)
        .where(RegistroAsistencia.periodo == periodo, RegistroAsistencia.estado.in_(("LICENCIA", "ACCIDENTE")))
        .join(Empleado, Empleado.id == RegistroAsistencia.id_empleado)
    )
    if id_empresa:
        q = q.where(Empleado.id_empresa == id_empresa)
    filas = (await db.execute(q)).scalars().all()
    if not filas:
        return {"periodo": periodo, "trabajadores": []}

    dias_por_emp: dict[int, list[int]] = {}
    for f in filas:
        dias_por_emp.setdefault(f.id_empleado, []).append(f.dia)

    emp_ids = list(dias_por_emp.keys())
    empleados = {
        e.id: e for e in (await db.execute(select(Empleado).where(Empleado.id.in_(emp_ids)))).scalars().all()
    }

    periodo_ant = _periodo_anterior(periodo)
    liqs_ant = (await db.execute(
        select(Liquidacion).where(Liquidacion.periodo == periodo_ant, Liquidacion.id_empleado.in_(emp_ids))
    )).scalars().all()
    rima_por_emp = {liq.id_empleado: liq.total_imponible for liq in liqs_ant}

    trabajadores = []
    for emp_id, dias in dias_por_emp.items():
        emp = empleados.get(emp_id)
        if not emp:
            continue
        dias.sort()
        trabajadores.append({
            "id_empleado": emp_id,
            "nombre": f"{emp.nombres} {emp.apellido_paterno}",
            "rut": emp.rut,
            "dias_licencia": len(dias),
            "fecha_desde": date(year, month, dias[0]).isoformat(),
            "fecha_hasta": date(year, month, dias[-1]).isoformat(),
            "rango_continuo": dias == list(range(dias[0], dias[-1] + 1)),
            "rima": float(rima_por_emp[emp_id]) if rima_por_emp.get(emp_id) is not None else None,
            "periodo_rima": periodo_ant,
        })
    trabajadores.sort(key=lambda t: t["nombre"])
    return {"periodo": periodo, "trabajadores": trabajadores}


class AsistenciaGuardarIn(BaseModel):
    celdas: list[AsistenciaCeldaIn]

@router.post("/asistencia/{periodo}/guardar", dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN", "RRHH"))])
async def guardar_asistencia_lote(periodo: str, body: AsistenciaGuardarIn, db: AsyncSession = Depends(get_db)):
    """Guarda múltiples celdas de asistencia en una sola transacción."""
    existentes = {
        (r.id_empleado, r.dia): r
        for r in (await db.execute(
            select(RegistroAsistencia).where(RegistroAsistencia.periodo == periodo)
        )).scalars().all()
    }
    for celda in body.celdas:
        if celda.estado not in ("VERDE", "ROJO", "AUSENTE", "LICENCIA", "ACCIDENTE", "PERMISO", "PERMISO_CG"):
            continue
        row = existentes.get((celda.id_empleado, celda.dia))
        if row:
            row.estado = celda.estado
        else:
            db.add(RegistroAsistencia(periodo=periodo, id_empleado=celda.id_empleado, dia=celda.dia, estado=celda.estado))
    await db.flush()
    return {"ok": True, "guardados": len(body.celdas)}
