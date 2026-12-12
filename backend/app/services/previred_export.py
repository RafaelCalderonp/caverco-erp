"""
Caverco ERP — Generador de archivo Previred
Formato Estándar Largo Variable por Separador (vigente con reforma previsional,
campos 92-95: RIMA, Tipo de Jornada, Expectativa de Vida, Rentabilidad Protegida).
105 campos separados por ';', un registro por trabajador.
"""
from io import StringIO
from app.models.rrhh import Liquidacion, Empleado

# ── Tablas de equivalencia ──────────────────────────────────────────────────

# Tabla N°10: códigos AFP (numérico de 2 dígitos)
_AFP_CODIGO = {
    3: "03", 5: "05", 8: "08", 29: "29",
    33: "33", 34: "34", 35: "35",
}

# Tabla N°16: códigos institución de salud
_ISAPRE_CODIGO = {
    1: "01", 2: "02", 3: "03", 4: "04",
    5: "05", 7: "07", 10: "10", 11: "11",
    12: "12", 25: "25",
}
_COD_FONASA = "07"

import unicodedata


def _norm(txt: str | None) -> str:
    t = unicodedata.normalize("NFKD", (txt or "").lower())
    return "".join(c for c in t if c.isalnum())


# Códigos oficiales Previred por NOMBRE (los códigos internos del ERP no
# coinciden con los de Previred). Tabla N°10 AFP, N°16 Salud, N°19 Mutual.
_AFP_POR_NOMBRE = {"cuprum": "03", "habitat": "05", "provida": "08", "planvital": "29",
                   "capital": "33", "modelo": "34", "uno": "35"}
_SALUD_POR_NOMBRE = {"banmedica": "01", "consalud": "02", "vidatres": "03", "colmena": "04",
                     "cruzblanca": "05", "fonasa": "07", "nuevamasvida": "10", "isalud": "11",
                     "fundacion": "12", "cruzdelnorte": "25", "esencial": "28"}
_MUTUAL_POR_NOMBRE = {"achs": "01", "asociacionchilenadeseguridad": "01",
                      "mutual": "02", "mutualdeseguridad": "02", "mutualdeseguridadcchc": "02",
                      "ist": "03", "institutodeseguridaddeltrabajo": "03", "institutodeseguridaddeltrabajoist": "03"}


def _codigo_por_nombre(tabla: dict, nombre: str | None, defecto: str) -> str:
    n = _norm(nombre).removeprefix("afp").removeprefix("isapre")
    if n in tabla:
        return tabla[n]
    for clave, cod in tabla.items():
        if clave in n:
            return cod
    return defecto


# Tabla N°20: RUT de la entidad pagadora del subsidio, por código de salud.
_RUT_PAGADORA_POR_SALUD = {"01": "96572800-7", "02": "96856780-2", "03": "96502530-8", "04": "76296619-0",
                           "05": "96501450-0", "28": "96936100-0", "07": "61603000-0", "10": "96504160-5",
                           "11": "76334370-7", "12": "71235700-2", "25": "79906120-1"}


# Accidente del trabajo: paga la mutual de la empresa, o el ISL si no tiene (Tabla 20).
_RUT_PAGADORA_POR_MUTUAL = {"01": "70360100-6", "02": "70285100-9", "03": "70015580-3", "00": "61533000-0"}


def _uf_previred(valor) -> str:
    """Plan en UF con coma decimal, ej. 3,44 / 4,0241."""
    txt = f"{float(valor):.4f}".rstrip("0").rstrip(".")
    return txt.replace(".", ",") if "." in txt else txt + ",00"


# ── Helpers ─────────────────────────────────────────────────────────────────

def _rut_limpio(rut: str) -> str:
    return rut.replace(".", "").replace("-", "").upper()


def _split_rut(rut: str) -> tuple[str, str]:
    limpio = _rut_limpio(rut)
    return limpio[:-1], limpio[-1]


def _dv_esperado(rut_num: str) -> str:
    suma, mult = 0, 2
    for c in reversed(rut_num):
        suma += int(c) * mult
        mult = 2 if mult == 7 else mult + 1
    resto = 11 - (suma % 11)
    return {11: "0", 10: "K"}.get(resto, str(resto))


def _validar_empleado(emp: Empleado, liq: Liquidacion):
    errores = []
    if not emp.rut:
        errores.append(f"empleado {emp.id} sin RUT")
    else:
        rut_num, rut_dv = _split_rut(emp.rut)
        if not rut_num.isdigit() or _dv_esperado(rut_num) != rut_dv:
            errores.append(f"RUT inválido para empleado {emp.id}: {emp.rut}")
    if not emp.apellido_paterno:
        errores.append(f"empleado {emp.id} sin primer apellido")
    if not emp.nombres:
        errores.append(f"empleado {emp.id} sin nombres")
    if liq.total_imponible is None:
        errores.append(f"liquidación {liq.id} (empleado {emp.id}) sin total_imponible")
    if errores:
        raise ValueError("Datos inválidos para Previred: " + "; ".join(errores))


def _periodo_fmt(periodo: str) -> str:
    """YYYY-MM → mmaaaa"""
    anio, mes = periodo.split("-")
    return mes + anio


def _tramo_af(n_cargas: int, renta_imponible: int) -> str:
    """Tramo asignación familiar según renta (Tabla N°8). Simplificado."""
    if not n_cargas:
        return "D"
    # Tramos 2025 aprox. (actualizados por Previred según IPC)
    if renta_imponible <= 387205:
        return "A"
    if renta_imponible <= 569124:
        return "B"
    if renta_imponible <= 877870:
        return "C"
    return "D"


def generar_csv_previred(
    liquidaciones: list[Liquidacion],
    empleados_por_id: dict[int, Empleado],
    centro_costo_por_emp: dict[int, str] | None = None,
    empresa=None,
    movimientos: dict | None = None,
) -> str:
    """
    Genera el TXT de 105 campos según formato Largo Variable por Separador v58.

    liquidaciones: liquidaciones EMITIDAS de un período/empresa.
    empleados_por_id: dict id_empleado → Empleado (con afp_rel/isapre_rel cargados).
    centro_costo_por_emp: dict id_empleado → código CC (opcional).
    """
    buf = StringIO()
    centro_costo_por_emp = centro_costo_por_emp or {}

    for liq in liquidaciones:
        emp = empleados_por_id.get(liq.id_empleado)
        if emp is None:
            raise ValueError(f"No se encontró empleado {liq.id_empleado}")
        _validar_empleado(emp, liq)

        rut_num, rut_dv = _split_rut(emp.rut)

        # ── Datos AFP ───────────────────────────────────────────────────────
        afp_codigo  = _codigo_por_nombre(_AFP_POR_NOMBRE, emp.afp_rel.nombre, "00") if emp.afp_rel else "00"
        renta_imp   = int(liq.total_imponible or 0)
        # Previred informa la cotización obligatoria incluyendo el aporte del empleador (0,1%).
        cot_afp     = int(liq.descuento_afp or 0) + int(getattr(liq, "aporte_empleador_afp", 0) or 0)
        sis         = int(liq.sis_empleador or 0)
        regimen     = "AFP" if afp_codigo != "00" else "SIP"

        # ── Datos salud ─────────────────────────────────────────────────────
        es_fonasa   = emp.isapre_rel.es_fonasa if emp.isapre_rel else True
        cod_salud   = _COD_FONASA if es_fonasa else _codigo_por_nombre(
                          _SALUD_POR_NOMBRE, emp.isapre_rel.nombre if emp.isapre_rel else "", "00")
        plan_uf     = getattr(emp, "valor_isapre_uf", None) or 0
        moneda_plan = "2" if (not es_fonasa and float(plan_uf) > 0) else "1"
        cot_pactada = _uf_previred(plan_uf) if moneda_plan == "2" else "0"
        ri_ips      = renta_imp if es_fonasa else 0   # campo 64: base de Fonasa / ISL

        cot_fonasa  = int(liq.descuento_salud or 0) if es_fonasa else 0
        ri_isapre   = renta_imp if not es_fonasa else 0
        cot_isapre  = int(liq.descuento_salud or 0) if not es_fonasa else 0
        cot_adic    = int(liq.adicional_salud or 0) if not es_fonasa else 0

        # ── AFC ─────────────────────────────────────────────────────────────
        ri_sc   = renta_imp
        afc_trab = int(liq.afc_trabajador or 0)
        afc_emp  = int(liq.afc_empleador or 0)

        # ── APVI (Ahorro Previsional Voluntario Individual) ─────────────────
        # Solo se informa automáticamente cuando el APV se deposita en la misma
        # AFP del trabajador. Código de institución: el de la AFP a 3 dígitos
        # (Tabla N°11). Forma de pago "1" = directa (la entera el empleador).
        # Verificar contra el manual de Previred antes de usar en producción.
        apv_monto = int(getattr(liq, "apv", 0) or 0)
        apv_inst = (getattr(emp, "apv_institucion", None) or "").strip().lower()
        afp_nom = (emp.afp_rel.nombre if emp.afp_rel else "").lower()
        apv_misma_afp = apv_monto > 0 and (not apv_inst or apv_inst in (afp_nom, f"afp {afp_nom}"))
        apvi_codigo = afp_codigo.zfill(3) if apv_misma_afp and afp_codigo != "00" else "000"
        apvi_forma  = "1" if apv_misma_afp else "0"
        apvi_monto  = str(apv_monto) if apv_misma_afp else "0"

        # ── Mutual (empresa) y aportes de la reforma ───────────────────────
        cod_mutual  = _codigo_por_nombre(_MUTUAL_POR_NOMBRE, getattr(empresa, "mutualidad", None), "00") if empresa else "00"
        mutual_monto = int(getattr(liq, "mutual_empleador", 0) or 0)
        ri_mutual   = renta_imp if cod_mutual != "00" else 0
        cot_isl     = mutual_monto if cod_mutual == "00" else 0
        if cot_isl and not ri_ips:
            ri_ips = renta_imp
        expectativa = int(getattr(liq, "seguro_social_empleador", 0) or 0)
        rent_prot   = int(getattr(liq, "rentabilidad_protegida_empleador", 0) or 0)

        # ── Movimientos de personal (Tabla 7): el primero va en la línea
        # principal; los siguientes en líneas adicionales (tipo de línea 01).
        movs = (movimientos or {}).get(emp.id) or []

        def _mov(m):
            if not m:
                return "0", "", "", "0", "0", ""
            rut_p, dv_p = "0", ""
            if m["codigo"] == "3" and _RUT_PAGADORA_POR_SALUD.get(cod_salud):
                rut_p, dv_p = _RUT_PAGADORA_POR_SALUD[cod_salud].split("-")
            elif m["codigo"] == "6":
                rut_p, dv_p = _RUT_PAGADORA_POR_MUTUAL.get(cod_mutual, "61533000-0").split("-")
            return (m["codigo"], m["desde"].strftime("%d-%m-%Y"), m["hasta"].strftime("%d-%m-%Y"),
                    str(m.get("rima") or 0), rut_p, dv_p)

        mov_codigo, mov_desde, mov_hasta, rima, rut_pag, dv_pag = _mov(movs[0] if movs else None)

        # ── Datos generales ─────────────────────────────────────────────────
        sexo        = (emp.genero or "M").upper()[:1]
        if sexo not in ("M", "F"):
            sexo = "M"
        nacl_lower  = (emp.nacionalidad or "Chilena").lower()
        nacionalidad = "0" if "chile" in nacl_lower else "1"
        n_cargas    = int(emp.n_cargas or 0)
        asig_fam    = int(liq.asig_familiar or 0)
        dias        = int(liq.dias_trabajados or 30)
        periodo_d   = _periodo_fmt(liq.periodo)
        tramo_af    = _tramo_af(n_cargas, renta_imp)
        cc_codigo   = (centro_costo_por_emp.get(emp.id) or "")[:20]

        # ── 105 campos ──────────────────────────────────────────────────────
        f = [
            # 1-Datos Trabajador
            rut_num,           # 1  RUT
            rut_dv,            # 2  DV
            emp.apellido_paterno[:30],   # 3  Apellido Paterno
            (emp.apellido_materno or "")[:30],  # 4  Apellido Materno
            emp.nombres[:30],  # 5  Nombres
            sexo,              # 6  Sexo (M/F)
            nacionalidad,      # 7  Nacionalidad (0=Chileno, 1=Extranjero)
            "01",              # 8  Tipo Pago (01=Remuneraciones del mes)
            periodo_d,         # 9  Período Desde (mmaaaa)
            "",                # 10 Período Hasta (condicional — blank en nómina regular)
            regimen,           # 11 Régimen Previsional (AFP/INP/SIP)
            "0",               # 12 Tipo Trabajador (0=Activo no pensionado)
            str(dias),         # 13 Días Trabajados
            "00",              # 14 Tipo de Línea (00=Línea Principal)
            mov_codigo,        # 15 Código Movimiento Personal (0=Sin Movimiento, 3=Subsidios)
            mov_desde,         # 16 Fecha Desde (dd-mm-aaaa)
            mov_hasta,         # 17 Fecha Hasta (dd-mm-aaaa)
            tramo_af,          # 18 Tramo Asignación Familiar
            str(n_cargas),     # 19 N° Cargas Simples
            "0",               # 20 N° Cargas Maternales
            "0",               # 21 N° Cargas Inválidas
            str(asig_fam),     # 22 Asignación Familiar ($)
            "0",               # 23 Asignación Familiar Retroactiva
            "0",               # 24 Reintegro Cargas Familiares
            "N",               # 25 Solicitud Trabajador Joven

            # 2-Datos AFP
            afp_codigo,        # 26 Código AFP
            str(renta_imp),    # 27 Renta Imponible AFP
            str(cot_afp),      # 28 Cotización Obligatoria AFP
            str(sis),          # 29 Cotización SIS (empleador)
            "0",               # 30 Ahorro Voluntario AFP
            "0",               # 31 Renta Imp. Sustitutiva AFP
            "00,00",           # 32 Tasa Pactada (Sustitutiva)
            "0",               # 33 Aporte Indemn. Sustitutiva
            "00",              # 34 N° Períodos Sustitutiva
            "",                # 35 Período desde Sustitutiva
            "",                # 36 Período hasta Sustitutiva
            "",                # 37 Puesto Trabajo Pesado
            "00,00",           # 38 % Cotización Trabajo Pesado
            "0",               # 39 Cotización Trabajo Pesado

            # 3-APVI
            apvi_codigo,       # 40 Código Institución APVI
            "",                # 41 N° Contrato APVI
            apvi_forma,        # 42 Forma Pago APVI
            apvi_monto,        # 43 Cotización APVI
            "0",               # 44 Depósitos Convenidos

            # 4-APVC
            "000",             # 45 Código Institución APVC
            "",                # 46 N° Contrato APVC
            "0",               # 47 Forma Pago APVC
            "0",               # 48 Cotización Trabajador APVC
            "0",               # 49 Cotización Empleador APVC

            # 5-Afiliado Voluntario
            "0",               # 50 RUT Afiliado Voluntario
            "",                # 51 DV Afiliado Voluntario
            "",                # 52 Apellido Paterno AV
            "",                # 53 Apellido Materno AV
            "",                # 54 Nombres AV
            "0",               # 55 Código Movimiento Personal AV
            "",                # 56 Fecha desde AV
            "",                # 57 Fecha hasta AV
            "0",               # 58 Código AFP AV
            "0",               # 59 Monto Capitalización Voluntaria
            "0",               # 60 Monto Ahorro Voluntario
            "0",               # 61 N° Períodos Cotización

            # 6-IPS/ISL/Fonasa
            "0000",            # 62 Código EX-Caja Régimen (no IPS)
            "00,00",           # 63 Tasa Cotización Ex-Caja
            str(ri_ips),       # 64 Renta Imponible IPS / ISL / Fonasa
            "0",               # 65 Cotización Obligatoria IPS
            "0",               # 66 Renta Imponible Desahucio
            "0",               # 67 Código Ex-Caja Régimen Desahucio
            "00,00",           # 68 Tasa Cotización Desahucio
            "0",               # 69 Cotización Desahucio
            str(cot_fonasa),   # 70 Cotización Fonasa (7% renta si Fonasa, 0 si Isapre)
            str(cot_isl),      # 71 Cotización Acc. Trabajo ISL (0 si tiene mutual externa)
            "0",               # 72 Bonificación Ley 15.386
            "0",               # 73 Descuento Cargas Familiares IPS
            "0",               # 74 Bonos Gobierno

            # 7-Datos Salud
            cod_salud,         # 75 Código Institución Salud
            "",                # 76 N° FUN
            str(ri_isapre),    # 77 Renta Imponible Isapre
            moneda_plan,       # 78 Moneda plan pactado (1=pesos, 2=UF)
            cot_pactada,       # 79 Cotización Pactada (UF con coma, ej. 3,44)
            str(cot_isapre),   # 80 Cotización Obligatoria Isapre
            str(cot_adic),     # 81 Cotización Adicional Voluntaria
            "0",               # 82 Monto GES

            # 8-CCAF (sin CCAF)
            "0",               # 83 Código CCAF
            "0",               # 84 Renta Imponible CCAF
            "0",               # 85 Créditos Personales CCAF
            "0",               # 86 Descuento Dental CCAF
            "0",               # 87 Descuentos Leasing CCAF
            "0",               # 88 Seguro Vida CCAF
            "0",               # 89 Otros Descuentos CCAF
            "0",               # 90 Cotización no afiliado Isapre (CCAF)
            "0",               # 91 Descuento Cargas Familiares CCAF
            rima,              # 92 RIMA proporcional a los días con licencia
            "1",               # 93 Tipo de Jornada (1=Completa, 2=Parcial)
            str(expectativa),  # 94 Cotización Expectativa de Vida
            str(rent_prot),    # 95 Cotización Rentabilidad Protegida

            # 9-Mutualidad (sin mutual — ISL queda en 0 también salvo config empresa)
            cod_mutual,        # 96 Código Mutual
            str(ri_mutual),    # 97 Renta Imponible Mutual
            str(mutual_monto if cod_mutual != "00" else 0),  # 98 Cotización Accidente Trabajo Mutual
            "0",               # 99 Sucursal pago Mutual

            # 10-AFC
            str(ri_sc),        # 100 Renta Imponible Seguro Cesantía
            str(afc_trab),     # 101 Aporte Trabajador Seguro Cesantía
            str(afc_emp),      # 102 Aporte Empleador Seguro Cesantía

            # 11-Pagador Subsidios
            rut_pag,           # 103 RUT Pagadora Subsidio (Tabla 20)
            dv_pag,            # 104 DV Pagadora Subsidio

            # 12-Centro de Costos
            cc_codigo,         # 105 Centro de Costos
        ]

        assert len(f) == 105, f"Se esperaban 105 campos, se generaron {len(f)}"
        buf.write(";".join(f) + "\n")

        # Líneas adicionales: un movimiento de personal más cada una, según
        # "Especificación Líneas Especiales" (Nuevo Movimiento de Personal).
        for m in movs[1:]:
            c, d1, d2, rima_m, rut_m, dv_m = _mov(m)
            g = ["0"] * 105
            g[0:12] = f[0:12]
            g[12], g[13], g[14], g[15], g[16] = "0", "01", c, d1, d2
            for k in (17, 24, 34, 35, 36, 40, 45, 50, 51, 52, 53, 55, 56, 75):
                g[k] = ""
            g[31], g[37], g[62], g[67] = "00,00", "00,00", "00,00", "00,00"
            g[33] = "00"
            g[39], g[44] = "000", "000"
            g[61] = "0000"
            g[25] = afp_codigo
            g[74] = cod_salud
            g[91] = rima_m
            g[92] = "1"
            g[95] = cod_mutual
            g[102], g[103] = rut_m, dv_m
            g[104] = cc_codigo
            buf.write(";".join(g) + "\n")

    return buf.getvalue()
