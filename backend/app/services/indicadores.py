"""
Caverco ERP — Indicadores previsionales versionados.

Fuente de verdad: tablas erp.valores_uf_utm / erp.tramos_impuesto_unico,
versionadas por período (YYYY-MM). Esto permite auditar exactamente qué
UF/UTM/tramos de impuesto se usaron en cada liquidación ya emitida, en vez
de depender de constantes hardcodeadas en el código que cambian cada año.

Si un período no tiene fila en BD, se siembra automáticamente desde
PreviredService (API Gateway o fallback hardcoded) y se persiste, dejando
registro de la fuente (`fuente` = API_GATEWAY / FALLBACK).
"""
import logging
from decimal import Decimal
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.rrhh import Empleado, ValorUfUtm, TramoImpuestoUnico, Contrato, Empresa
from sqlalchemy import delete
from app.services.liquidaciones import IndicadoresPrevired, TRAMOS_IU_2026, calcular_tramos_desde_utm
from app.services.previred import get_previred_service
from app.services.uf_utm_oficial import uf_ultimo_dia, utm_del_mes, ultimo_dia, previred_publica_periodo

log = logging.getLogger(__name__)


async def obtener_valor_periodo(db: AsyncSession, periodo: str) -> ValorUfUtm | None:
    result = await db.execute(select(ValorUfUtm).where(ValorUfUtm.periodo == periodo))
    return result.scalar_one_or_none()


async def obtener_tramos_periodo(db: AsyncSession, periodo: str) -> list[TramoImpuestoUnico]:
    result = await db.execute(
        select(TramoImpuestoUnico).where(TramoImpuestoUnico.periodo == periodo).order_by(TramoImpuestoUnico.desde)
    )
    return list(result.scalars().all())


async def asegurar_indicadores(db: AsyncSession, periodo: str) -> None:
    """Si el período no está versionado en BD, lo siembra desde Previred/fallback."""
    if await obtener_valor_periodo(db, periodo) is None:
        year, month = int(periodo[:4]), int(periodo[5:7])
        svc = get_previred_service()
        raw = await svc.obtener_indicadores(year, month)
        fuente = raw.get("_fuente", "FALLBACK")

        db.add(ValorUfUtm(
            periodo=periodo,
            valor_uf=raw["uf"], valor_utm=raw["utm"],
            sueldo_minimo=raw["sueldo_minimo"], tope_gratificacion=raw["tope_gratif"],
            renta_tope_afp=raw["renta_tope_afp"], renta_tope_afc=raw["renta_tope_afc"],
            sis=raw["sis"],
            aporte_empleador_afp=raw.get("aporte_empleador_afp", Decimal("0.001")),
            seguro_social=raw.get("seguro_social", Decimal("0.009")),
            rentabilidad_protegida=raw.get("rentabilidad_protegida", Decimal("0.009")),
            fuente=fuente,
        ))
        await db.flush()
        log.warning("Indicadores %s no existían en BD — sembrados desde %s", periodo, fuente)

    if not await obtener_tramos_periodo(db, periodo):
        val = await obtener_valor_periodo(db, periodo)
        utm = val.valor_utm if val else Decimal("46129")
        tramos_seed = calcular_tramos_desde_utm(utm)
        for desde, hasta, factor, rebaja in tramos_seed:
            db.add(TramoImpuestoUnico(periodo=periodo, desde=desde, hasta=hasta, factor=factor, monto_rebaja=rebaja))
        await db.flush()
        log.warning("Tramos impuesto único %s sembrados desde UTM=%s", periodo, utm)


async def refrescar_indicadores(db: AsyncSession, periodo: str) -> None:
    """Re-fetch desde Gael Cloud y sobreescribe el registro en BD para el período."""
    year, month = int(periodo[:4]), int(periodo[5:7])
    svc = get_previred_service()
    svc.limpiar_cache()
    raw = await svc.obtener_indicadores(year, month)
    fuente = raw.get("_fuente", "FALLBACK")

    existing = await obtener_valor_periodo(db, periodo)
    if existing:
        existing.valor_uf           = raw["uf"]
        existing.valor_utm          = raw["utm"]
        existing.sueldo_minimo      = raw["sueldo_minimo"]
        existing.tope_gratificacion = raw["tope_gratif"]
        existing.renta_tope_afp     = raw["renta_tope_afp"]
        existing.renta_tope_afc     = raw["renta_tope_afc"]
        existing.sis                = raw["sis"]
        existing.aporte_empleador_afp = raw.get("aporte_empleador_afp", Decimal("0.001"))
        existing.seguro_social      = raw.get("seguro_social", Decimal("0.009"))
        existing.rentabilidad_protegida = raw.get("rentabilidad_protegida", Decimal("0.009"))
        existing.fuente             = fuente
        existing.uf_verificada      = False
        existing.utm_verificada     = False
    else:
        db.add(ValorUfUtm(
            periodo=periodo,
            valor_uf=raw["uf"], valor_utm=raw["utm"],
            sueldo_minimo=raw["sueldo_minimo"], tope_gratificacion=raw["tope_gratif"],
            renta_tope_afp=raw["renta_tope_afp"], renta_tope_afc=raw["renta_tope_afc"],
            sis=raw["sis"],
            aporte_empleador_afp=raw.get("aporte_empleador_afp", Decimal("0.001")),
            seguro_social=raw.get("seguro_social", Decimal("0.009")),
            rentabilidad_protegida=raw.get("rentabilidad_protegida", Decimal("0.009")),
            fuente=fuente,
        ))
    await db.flush()

    # Recalcular tramos IU desde el nuevo UTM
    utm_nuevo = raw["utm"]
    await db.execute(delete(TramoImpuestoUnico).where(TramoImpuestoUnico.periodo == periodo))
    for desde, hasta, factor, rebaja in calcular_tramos_desde_utm(utm_nuevo):
        db.add(TramoImpuestoUnico(periodo=periodo, desde=desde, hasta=hasta, factor=factor, monto_rebaja=rebaja))
    await db.flush()
    log.info("Indicadores y tramos IU %s refrescados desde %s (UTM=%s)", periodo, fuente, utm_nuevo)


async def construir_indicadores(db: AsyncSession, emp: Empleado, periodo: str) -> IndicadoresPrevired:
    """Construye los indicadores del período combinando BD versionada (UF/UTM/tramos/topes)
    con las tasas propias del empleado, ya gobernadas por las tablas erp.afp / erp.tipo_contrato."""
    await asegurar_indicadores(db, periodo)
    val          = await obtener_valor_periodo(db, periodo)
    tramos_rows  = await obtener_tramos_periodo(db, periodo)
    tramos       = [(t.desde, t.hasta, t.factor, t.monto_rebaja) for t in tramos_rows]

    tasa_afp = emp.afp_rel.tasa if emp.afp_rel else Decimal("0.1144")

    empresa = await db.get(Empresa, emp.id_empresa)
    tasa_mutual = empresa.tasa_mutual if empresa and empresa.tasa_mutual is not None else Decimal("0.0348")

    # Tasas AFC según el tipo del contrato vigente EN EL PERÍODO (un contrato
    # finiquitado dentro del mes también cuenta); la ficha del trabajador solo
    # como respaldo, porque puede quedar desactualizada.
    import calendar as _cal
    from datetime import date as _date
    from sqlalchemy import or_ as _or
    y, m = int(periodo[:4]), int(periodo[5:7])
    fin = _date(y, m, _cal.monthrange(y, m)[1])
    contrato = (await db.execute(
        select(Contrato)
        .options(selectinload(Contrato.tipo_contrato_rel))
        .where(Contrato.id_empleado == emp.id, Contrato.fecha_inicio <= fin,
               _or(Contrato.fecha_termino_real.is_(None), Contrato.fecha_termino_real >= _date(y, m, 1)))
        .order_by(Contrato.fecha_inicio.desc())
        .limit(1)
    )).scalar_one_or_none()
    tc = (contrato.tipo_contrato_rel if contrato and contrato.tipo_contrato_rel else None) or emp.tipo_contrato_rel
    if tc is not None and tc.afc_empleador is not None:
        afc_emp  = tc.afc_empleador
        afc_trab = tc.afc_trabajador or Decimal("0")
    else:
        afc_emp  = Decimal("0.030")
        afc_trab = Decimal("0")

    return IndicadoresPrevired(
        periodo=periodo,
        uf=val.valor_uf, utm=val.valor_utm, sis=val.sis,
        sueldo_minimo=val.sueldo_minimo, tope_gratif=val.tope_gratificacion,
        renta_tope_afp=val.renta_tope_afp, renta_tope_afc=val.renta_tope_afc,
        tasa_afp=tasa_afp, tasa_salud=Decimal("0.07"),
        afc_empleador_tasa=afc_emp, afc_trabajador_tasa=afc_trab,
        aporte_empleador_afp=val.aporte_empleador_afp, seguro_social=val.seguro_social,
        rentabilidad_protegida=val.rentabilidad_protegida, tasa_mutual=tasa_mutual,
        tramos_iu=tramos or TRAMOS_IU_2026,
    )


async def _recalcular_tramos(db: AsyncSession, periodo: str, utm: Decimal) -> None:
    await db.execute(delete(TramoImpuestoUnico).where(TramoImpuestoUnico.periodo == periodo))
    for desde, hasta, factor, rebaja in calcular_tramos_desde_utm(utm):
        db.add(TramoImpuestoUnico(periodo=periodo, desde=desde, hasta=hasta, factor=factor, monto_rebaja=rebaja))


async def verificar_uf_utm(db: AsyncSession, periodo: str) -> ValorUfUtm:
    """Confirma la UF del último día del mes y la UTM del mes contra la fuente
    oficial y las corrige si difieren. Lo ingresado a mano no se toca."""
    await asegurar_indicadores(db, periodo)
    val = await obtener_valor_periodo(db, periodo)
    if (not val.uf_verificada or not val.utm_verificada) and val.fuente == "API_GATEWAY":
        # 1° fuente: lo publicado por Previred para el período (vía Gael Cloud).
        year, month = int(periodo[:4]), int(periodo[5:7])
        datos = await get_previred_service().obtener_indicadores(year, month)
        raw = datos.get("_raw")
        uf_ok, utm_ok = previred_publica_periodo(raw, periodo)
        if not (uf_ok and utm_ok):
            log.warning("Previred %s: UF fin de mes=%s, UTM del mes=%s. Textos UF/UTM recibidos: %s",
                        periodo, uf_ok, utm_ok,
                        {k: v for k, v in (raw or {}).items() if "uf" in k.lower() or "utm" in k.lower()})
        if uf_ok and not val.uf_verificada:
            val.valor_uf, val.uf_verificada = datos["uf"], True
        if utm_ok and not val.utm_verificada:
            if datos["utm"] != val.valor_utm:
                val.valor_utm = datos["utm"]
                await _recalcular_tramos(db, periodo, datos["utm"])
            val.utm_verificada = True
    if not val.uf_verificada:
        uf = await uf_ultimo_dia(periodo)
        if uf is not None:
            val.valor_uf, val.uf_verificada = uf, True
    if not val.utm_verificada:
        utm = await utm_del_mes(periodo)
        if utm is not None:
            if utm != val.valor_utm:
                val.valor_utm = utm
                await _recalcular_tramos(db, periodo, utm)
            val.utm_verificada = True
    await db.flush()
    return val


async def exigir_uf_utm(db: AsyncSession, periodo: str) -> None:
    """Impide calcular liquidaciones si no existe la UF del último día del mes o
    la UTM del mes para el período."""
    from fastapi import HTTPException
    val = await verificar_uf_utm(db, periodo)
    if val.cerrado:
        return
    faltan = []
    if not val.uf_verificada:
        faltan.append(f"la UF del último día del mes ({ultimo_dia(periodo):%d-%m-%Y})")
    if not val.utm_verificada:
        faltan.append(f"la UTM de {periodo}")
    if faltan:
        raise HTTPException(409, f"No existe {' ni '.join(faltan)} para el cálculo. "
                                 "Ingrésala en el panel de indicadores (Corregir UF/UTM) o inténtalo más tarde.")
