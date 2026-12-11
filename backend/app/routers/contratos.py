from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete, update
from sqlalchemy.orm import selectinload
from typing import List, Optional
from datetime import date
import io
import re
from urllib.parse import quote


def _fname(tipo: str, empleado, fecha: date | None = None) -> str:
    """Genera nombre de archivo: YYMMDD Tipo Nombre Apellido.docx"""
    d = fecha or date.today()
    yymmdd = d.strftime("%y%m%d")
    nombres = re.sub(r"[^A-Za-z0-9áéíóúÁÉÍÓÚñÑ ]", "", empleado.nombres or "").strip()
    apellido = re.sub(r"[^A-Za-z0-9áéíóúÁÉÍÓÚñÑ ]", "", empleado.apellido_paterno or "").strip()
    return f"{yymmdd} {tipo} {nombres} {apellido}.docx"

from app.core.database import get_db
from app.core.security import get_current_user, require_roles
from app.models.rrhh import (
    Contrato, AnexoContrato, ContratoDocumento, ContratoRequisitoObra,
    EntregaEpp, PactoHorasExtra, Empleado, Obra, CentroCosto, Cargo,
    Empresa, AFP, Isapre, TipoContrato, TipoAnexo, FiniquitoDT,
)
from app.services.contrato_word import (
    generar_contrato_docx, generar_anexo_docx, generar_epp_docx,
    generar_reglamento_docx, generar_pacto_horas_extra_docx,
    generar_amonestacion_docx, generar_carta_despido_docx, generar_finiquito_docx,
    CAUSALES_DESPIDO,
)
from app.services.capacitacion_word import generar_certificado_antiguedad_docx
from sqlalchemy import func
from app.services.correlativos import siguiente_codigo
from app.schemas.rrhh import (
    ContratoCreate, ContratoUpdate, ContratoOut,
    ContratoConTrabajadorCreate, ContratoConTrabajadorOut,
    AnexoContratoCreate, AnexoContratoOut,
    ContratoDocumentoCreate, ContratoDocumentoOut,
    ContratoRequisitoObraCreate, ContratoRequisitoObraUpdate, ContratoRequisitoObraOut,
    EntregaEppCreate, EntregaEppOut,
    PactoHorasExtraCreate, PactoHorasExtraOut,
    FiniquitoRatificacionCreate,
)

router = APIRouter(prefix="/contratos", tags=["Contratos"], dependencies=[Depends(get_current_user)])


async def _get_contrato_or_404(id: int, db: AsyncSession) -> Contrato:
    result = await db.execute(
        select(Contrato)
        .options(
            selectinload(Contrato.anexos),
            selectinload(Contrato.documentos),
            selectinload(Contrato.requisitos_obra),
            selectinload(Contrato.empleado),
        )
        .where(Contrato.id == id)
    )
    contrato = result.scalar_one_or_none()
    if contrato is None:
        raise HTTPException(404, "Contrato no encontrado")
    return contrato


@router.get("", response_model=List[ContratoOut])
async def listar_contratos(
    id_empleado: Optional[int] = None,
    estado: Optional[str] = None,
    id_obra: Optional[int] = None,
    id_empresa: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
):
    query = select(Contrato).options(selectinload(Contrato.empleado))
    if id_empresa is not None:
        query = query.join(Empleado, Empleado.id == Contrato.id_empleado).where(Empleado.id_empresa == id_empresa)
    if id_empleado is not None:
        query = query.where(Contrato.id_empleado == id_empleado)
    if estado is not None:
        query = query.where(Contrato.estado == estado)
    if id_obra is not None:
        query = query.where(Contrato.id_obra == id_obra)
    result = await db.execute(query.order_by(Contrato.fecha_inicio.desc()))
    return result.scalars().all()


@router.get("/duplicados-vigentes")
async def listar_duplicados_vigentes(id_empresa: Optional[int] = None, db: AsyncSession = Depends(get_db)):
    """Trabajadores con más de un contrato en estado vigente, para revisarlos."""
    query = select(Contrato).options(selectinload(Contrato.empleado)).where(Contrato.estado == "vigente")
    if id_empresa is not None:
        query = query.join(Empleado, Empleado.id == Contrato.id_empleado).where(Empleado.id_empresa == id_empresa)
    contratos = (await db.execute(query.order_by(Contrato.fecha_inicio))).scalars().all()
    por_emp: dict[int, list] = {}
    for c in contratos:
        por_emp.setdefault(c.id_empleado, []).append(c)
    salida = []
    for emp_id, cs in por_emp.items():
        if len(cs) < 2:
            continue
        e = cs[0].empleado
        salida.append({
            "id_empleado": emp_id,
            "nombre": f"{e.nombres} {e.apellido_paterno} {e.apellido_materno or ''}".strip() if e else f"#{emp_id}",
            "rut": e.rut if e else None,
            "contratos": [{"id": c.id, "numero_contrato": c.numero_contrato, "fecha_inicio": c.fecha_inicio.isoformat()} for c in cs],
        })
    return sorted(salida, key=lambda x: x["nombre"])


async def _validar_consistencia_empresa(data: dict, db: AsyncSession) -> None:
    """Valida que obra/centro de costo/cargo del contrato pertenezcan a la misma empresa del empleado.
    Además aplica las reglas de negocio:
    - La empresa debe tener al menos un cargo creado (requisito para cualquier contrato).
    - Para contratos POR_OBRA la empresa debe tener al menos una obra creada.
    """
    empleado = await db.get(Empleado, data["id_empleado"])
    if empleado is None:
        raise HTTPException(404, "Trabajador no encontrado")
    id_empresa = empleado.id_empresa

    # Regla 1: la empresa debe tener al menos un cargo
    n_cargos = (await db.execute(
        select(func.count()).select_from(Cargo).where(Cargo.id_empresa == id_empresa)
    )).scalar_one()
    if n_cargos == 0:
        raise HTTPException(
            400,
            "La empresa no tiene cargos registrados. Crea al menos un cargo antes de generar contratos."
        )

    # Regla 2: para contrato POR_OBRA la empresa debe tener obras
    id_tipo = data.get("id_tipo_contrato")
    if id_tipo:
        tipo = await db.get(TipoContrato, id_tipo)
        if tipo and tipo.codigo == "POR_OBRA":
            n_obras = (await db.execute(
                select(func.count()).select_from(Obra).where(Obra.id_empresa == id_empresa)
            )).scalar_one()
            if n_obras == 0:
                raise HTTPException(
                    400,
                    "La empresa no tiene obras registradas. Crea al menos una obra antes de generar un contrato por Obra o Faena."
                )

    checks = [
        (Obra, data.get("id_obra"), "La obra"),
        (CentroCosto, data.get("id_centro_costo"), "El centro de costo"),
        (Cargo, data.get("id_cargo"), "El cargo"),
    ]
    for modelo, valor, etiqueta in checks:
        if valor is None:
            continue
        entidad = await db.get(modelo, valor)
        if entidad is None or entidad.id_empresa != id_empresa:
            raise HTTPException(400, f"{etiqueta} no pertenece a la misma empresa del trabajador")


@router.get("/{id}", response_model=ContratoOut)
async def obtener_contrato(id: int, db: AsyncSession = Depends(get_db)):
    return await _get_contrato_or_404(id, db)


@router.get("/{id}/full")
async def obtener_contrato_full(id: int, db: AsyncSession = Depends(get_db)):
    """Devuelve contrato + todos sus sub-recursos en paralelo (reduce round-trips del frontend)."""
    import asyncio
    from app.models.rrhh import EntregaEpp, PactoHorasExtra
    from app.schemas.rrhh import AnexoContratoOut, ContratoRequisitoObraOut, EntregaEppOut, PactoHorasExtraOut

    contrato_q, anexos_q, requisitos_q, epps_q, pactos_q = await asyncio.gather(
        db.execute(
            select(Contrato)
            .options(selectinload(Contrato.empleado), selectinload(Contrato.anexos), selectinload(Contrato.requisitos_obra))
            .where(Contrato.id == id)
        ),
        db.execute(select(AnexoContrato).where(AnexoContrato.id_contrato == id)),
        db.execute(select(ContratoRequisitoObra).where(ContratoRequisitoObra.id_contrato == id)),
        db.execute(select(EntregaEpp).where(EntregaEpp.id_contrato == id)),
        db.execute(select(PactoHorasExtra).where(PactoHorasExtra.id_contrato == id)),
    )

    contrato = contrato_q.scalar_one_or_none()
    if contrato is None:
        raise HTTPException(404, "Contrato no encontrado")

    return {
        **ContratoOut.model_validate(contrato).model_dump(),
        "anexos":             [AnexoContratoOut.model_validate(a).model_dump() for a in anexos_q.scalars().all()],
        "requisitos_obra":    [ContratoRequisitoObraOut.model_validate(r).model_dump() for r in requisitos_q.scalars().all()],
        "entregas_epp":       [EntregaEppOut.model_validate(e).model_dump() for e in epps_q.scalars().all()],
        "pactos_horas_extra": [PactoHorasExtraOut.model_validate(p).model_dump() for p in pactos_q.scalars().all()],
    }


@router.get("/{id}/word")
async def descargar_contrato_word(id: int, formato: str = "A", db: AsyncSession = Depends(get_db)):
    contrato = await _get_contrato_or_404(id, db)
    empleado = await db.get(Empleado, contrato.id_empleado)
    if empleado is None:
        raise HTTPException(404, "Trabajador no encontrado")
    empresa = await db.get(Empresa, empleado.id_empresa)
    cargo = await db.get(Cargo, contrato.id_cargo) if contrato.id_cargo else None
    obra = await db.get(Obra, contrato.id_obra) if contrato.id_obra else None
    afp = await db.get(AFP, empleado.id_afp) if empleado.id_afp else None
    isapre = await db.get(Isapre, empleado.id_isapre) if empleado.id_isapre else None
    tipo_contrato = await db.get(TipoContrato, contrato.id_tipo_contrato)

    contenido = generar_contrato_docx(
        empresa=empresa,
        empleado=empleado,
        contrato=contrato,
        cargo_nombre=cargo.nombre if cargo else None,
        obra=obra,
        afp_nombre=afp.nombre if afp else None,
        isapre_nombre=isapre.nombre if isapre else None,
        tipo_contrato_codigo=tipo_contrato.codigo if tipo_contrato else None,
        formato=formato,
    )
    TIPO_LABEL = {
        "INDEFINIDO": "Contrato Indefinido",
        "PLAZO_FIJO": "Contrato Plazo Fijo",
        "POR_OBRA":   "Contrato por Obra",
        "HONORARIOS": "Contrato Honorarios",
    }
    tipo_label = TIPO_LABEL.get(tipo_contrato.codigo if tipo_contrato else "", "Contrato")
    nombre_archivo = _fname(tipo_label, empleado, contrato.fecha_contrato)
    return StreamingResponse(
        io.BytesIO(contenido),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(nombre_archivo)}"},
    )


@router.post("/con-trabajador", response_model=ContratoConTrabajadorOut, status_code=201,
             dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN", "RRHH"))])
async def crear_contrato_con_trabajador(data: ContratoConTrabajadorCreate, db: AsyncSession = Depends(get_db)):
    """Alta en un solo paso: crea el trabajador y su contrato a partir de un único formulario,
    evitando ingresar los mismos datos dos veces."""
    id_empresa = data.id_empresa

    # Regla 1: la empresa debe tener al menos un cargo
    n_cargos = (await db.execute(
        select(func.count()).select_from(Cargo).where(Cargo.id_empresa == id_empresa)
    )).scalar_one()
    if n_cargos == 0:
        raise HTTPException(
            400,
            "La empresa no tiene cargos registrados. Crea al menos un cargo antes de generar contratos."
        )

    # Regla 2: para contrato POR_OBRA la empresa debe tener obras
    if data.id_tipo_contrato:
        tipo = await db.get(TipoContrato, data.id_tipo_contrato)
        if tipo and tipo.codigo == "POR_OBRA":
            n_obras = (await db.execute(
                select(func.count()).select_from(Obra).where(Obra.id_empresa == id_empresa)
            )).scalar_one()
            if n_obras == 0:
                raise HTTPException(
                    400,
                    "La empresa no tiene obras registradas. Crea al menos una obra antes de generar un contrato por Obra o Faena."
                )

    # Regla 3: evitar altas duplicadas del mismo trabajador (ej. doble clic en "Generar Contrato")
    rut_normalizado = data.rut.replace(".", "").replace("-", "").upper()
    rut_normalizado_sql = func.upper(func.replace(func.replace(Empleado.rut, ".", ""), "-", ""))
    ya_existe = (await db.execute(
        select(func.count()).select_from(Empleado)
        .where(Empleado.id_empresa == id_empresa, rut_normalizado_sql == rut_normalizado)
    )).scalar_one()
    if ya_existe:
        raise HTTPException(
            400,
            f"Ya existe un trabajador con RUT {data.rut} en esta empresa. "
            "Si necesitas registrar un nuevo contrato para él, hazlo desde su ficha existente."
        )

    payload = data.model_dump()
    # Un anexo no modifica el contrato original: solo queda registrado con el
    # valor anterior y el nuevo. El contrato conserva lo que se firmó.
    campos_empleado = {
        "id_empresa", "rut", "nombres", "apellido_paterno", "apellido_materno",
        "fecha_nacimiento", "genero", "estado_civil", "nacionalidad",
        "direccion", "comuna", "region", "ciudad", "telefono",
        "email_personal", "email_corporativo", "id_departamento",
        "id_afp", "id_isapre", "valor_isapre_uf", "n_cargas",
        "banco", "tipo_cuenta", "numero_cuenta",
    }
    datos_empleado = {k: v for k, v in payload.items() if k in campos_empleado}
    datos_empleado["fecha_ingreso"] = data.fecha_inicio
    datos_empleado["sueldo_base"] = data.sueldo_bruto
    datos_empleado["colacion"] = data.colacion
    datos_empleado["movilizacion"] = data.movilizacion
    datos_empleado["id_cargo"] = data.id_cargo
    datos_empleado["id_centro_costo"] = data.id_centro_costo
    datos_empleado["id_obra"] = data.id_obra
    datos_empleado["id_tipo_contrato"] = data.id_tipo_contrato

    datos_empleado["codigo"] = await siguiente_codigo(db, data.id_empresa, "EMP")
    empleado = Empleado(**datos_empleado)
    db.add(empleado)
    await db.flush()

    datos_contrato = {
        "id_tipo_contrato", "id_obra", "id_centro_costo", "id_cargo",
        "fecha_contrato", "fecha_inicio", "fecha_termino_pactada",
        "sueldo_bruto", "colacion", "movilizacion", "horas_semanales", "jornada", "horario_detalle",
    }
    numero_contrato = await siguiente_codigo(db, data.id_empresa, "CT")
    contrato = Contrato(
        id_empleado=empleado.id,
        numero_contrato=numero_contrato,
        **{k: v for k, v in payload.items() if k in datos_contrato},
    )
    db.add(contrato)
    await db.commit()
    await db.refresh(empleado)
    await db.refresh(contrato)
    return ContratoConTrabajadorOut(id_empleado=empleado.id, id_contrato=contrato.id)


@router.post("", response_model=ContratoOut, status_code=201,
             dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN", "RRHH"))])
async def crear_contrato(data: ContratoCreate, db: AsyncSession = Depends(get_db)):
    payload = data.model_dump()
    await _validar_consistencia_empresa(payload, db)
    empleado = await db.get(Empleado, data.id_empleado)
    if not payload.get("numero_contrato"):
        payload["numero_contrato"] = await siguiente_codigo(db, empleado.id_empresa, "CT")
    contrato = Contrato(**payload)
    db.add(contrato)
    # Un contrato nuevo (ej. recontratación) pasa a ser la condición operativa
    # vigente del trabajador: se refleja en su ficha igual que en el alta inicial.
    # Reactiva el perfil si estaba desactivado de un vínculo anterior, para
    # que vuelva a aparecer en Registro de Asistencia y demás vistas filtradas
    # por "activo".
    empleado.activo = True
    empleado.id_tipo_contrato = data.id_tipo_contrato
    empleado.sueldo_base = data.sueldo_bruto
    empleado.colacion = data.colacion
    empleado.movilizacion = data.movilizacion
    if data.id_cargo:
        empleado.id_cargo = data.id_cargo
    if data.id_centro_costo:
        empleado.id_centro_costo = data.id_centro_costo
    if data.id_obra:
        empleado.id_obra = data.id_obra
    await db.commit()
    await db.refresh(contrato, ["empleado"])
    return contrato


@router.patch("/{id}", response_model=ContratoOut,
              dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN", "RRHH"))])
async def actualizar_contrato(id: int, data: ContratoUpdate, db: AsyncSession = Depends(get_db)):
    contrato = await _get_contrato_or_404(id, db)
    cambios = data.model_dump(exclude_unset=True)
    if {"id_obra", "id_centro_costo", "id_cargo"} & cambios.keys():
        datos_validacion = {
            "id_empleado": contrato.id_empleado,
            "id_obra": cambios.get("id_obra", contrato.id_obra),
            "id_centro_costo": cambios.get("id_centro_costo", contrato.id_centro_costo),
            "id_cargo": cambios.get("id_cargo", contrato.id_cargo),
        }
        await _validar_consistencia_empresa(datos_validacion, db)
    for field, value in cambios.items():
        setattr(contrato, field, value)
    # Sincronizar tipo contrato en perfil del empleado si cambió
    if "id_tipo_contrato" in cambios:
        empleado = await db.get(Empleado, contrato.id_empleado)
        if empleado:
            empleado.id_tipo_contrato = cambios["id_tipo_contrato"]
    await db.commit()
    await db.refresh(contrato, ["empleado"])
    return contrato


@router.delete("/{id}", status_code=204,
                dependencies=[Depends(require_roles("SUPERADMIN"))])
async def eliminar_contrato(id: int, db: AsyncSession = Depends(get_db)):
    """Elimina un contrato y sus registros asociados (anexos, documentos,
    entregas de EPP, requisitos de obra, pactos de horas extra). No toca al
    Empleado ni a otros contratos suyos. Reservado a SUPERADMIN: pensado para
    corregir altas erróneas (ej. contrato duplicado por error), no para bajas
    reales de trabajadores (que deben registrarse vía Finiquito)."""
    contrato = await _get_contrato_or_404(id, db)
    try:
        await db.execute(delete(ContratoDocumento).where(ContratoDocumento.id_contrato == id))
        await db.execute(delete(EntregaEpp).where(EntregaEpp.id_contrato == id))
        await db.execute(delete(ContratoRequisitoObra).where(ContratoRequisitoObra.id_contrato == id))
        await db.execute(delete(AnexoContrato).where(AnexoContrato.id_contrato == id))
        await db.execute(delete(PactoHorasExtra).where(PactoHorasExtra.id_contrato == id))
        await db.execute(update(Contrato).where(Contrato.id_contrato_origen == id).values(id_contrato_origen=None))
        await db.delete(contrato)
        await db.commit()
    except Exception as exc:
        await db.rollback()
        raise HTTPException(status_code=400, detail=f"No se pudo eliminar el contrato: {exc}")


@router.post("/{id}/finiquitar", response_model=ContratoOut,
             dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN", "RRHH"))])
async def finiquitar_contrato(
    id: int,
    id_motivo_termino: int,
    fecha_termino_real: date,
    db: AsyncSession = Depends(get_db),
):
    contrato = await _get_contrato_or_404(id, db)
    if contrato.estado != "vigente":
        raise HTTPException(400, "Solo se puede finiquitar un contrato vigente")
    contrato.estado = "finiquitado"
    contrato.id_motivo_termino = id_motivo_termino
    contrato.fecha_termino_real = fecha_termino_real if isinstance(fecha_termino_real, date) else date.fromisoformat(str(fecha_termino_real))
    await db.commit()
    await db.refresh(contrato, ["empleado"])
    return contrato


@router.post("/{id}/finiquito/ratificar", response_model=ContratoOut,
             dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN", "RRHH"))])
async def ratificar_finiquito(id: int, data: FiniquitoRatificacionCreate, db: AsyncSession = Depends(get_db)):
    """Registra la ratificación del finiquito (Art. 177 CT): ante notario, inspector
    del trabajo, presidente de sindicato, o firma electrónica avanzada vía DT online.
    Sin esta ratificación el finiquito no tiene poder liberatorio."""
    contrato = await _get_contrato_or_404(id, db)
    if contrato.estado != "finiquitado":
        raise HTTPException(400, "El contrato debe estar finiquitado antes de ratificar el finiquito")
    contrato.finiquito_ratificado = True
    contrato.finiquito_fecha_ratificacion = data.fecha_ratificacion
    contrato.finiquito_ministro_fe = data.ministro_fe
    await db.commit()
    await db.refresh(contrato, ["empleado"])
    return contrato


# ---- Anexos ----
@router.get("/{id}/anexos", response_model=List[AnexoContratoOut])
async def listar_anexos(id: int, db: AsyncSession = Depends(get_db)):
    await _get_contrato_or_404(id, db)
    result = await db.execute(
        select(AnexoContrato).where(AnexoContrato.id_contrato == id).order_by(AnexoContrato.fecha_anexo.desc())
    )
    return result.scalars().all()


@router.get("/{id}/anexos/{id_anexo}/word")
async def descargar_anexo_word(id: int, id_anexo: int, db: AsyncSession = Depends(get_db)):
    contrato = await _get_contrato_or_404(id, db)
    anexo = await db.get(AnexoContrato, id_anexo)
    if anexo is None or anexo.id_contrato != id:
        raise HTTPException(404, "Anexo no encontrado")
    tipo_anexo = await db.get(TipoAnexo, anexo.id_tipo_anexo)
    if tipo_anexo is None:
        raise HTTPException(400, "No hay un documento Word disponible para este tipo de anexo")

    empleado = await db.get(Empleado, contrato.id_empleado)
    if empleado is None:
        raise HTTPException(404, "Trabajador no encontrado")
    empresa = await db.get(Empresa, empleado.id_empresa)
    cargo = await db.get(Cargo, contrato.id_cargo) if contrato.id_cargo else None
    id_obra_origen = (anexo.valor_anterior or {}).get("id_obra")
    obra_origen = await db.get(Obra, id_obra_origen) if id_obra_origen else None
    obra_destino = await db.get(Obra, anexo.id_nueva_obra) if anexo.id_nueva_obra else None

    contenido = generar_anexo_docx(
        empresa=empresa,
        empleado=empleado,
        contrato=contrato,
        anexo=anexo,
        tipo_anexo_codigo=tipo_anexo.codigo,
        cargo_nombre=cargo.nombre if cargo else None,
        obra_origen=obra_origen,
        obra_destino=obra_destino,
    )
    nombre_archivo = _fname(f"Anexo {tipo_anexo.codigo}", empleado, anexo.fecha_anexo)
    return StreamingResponse(
        io.BytesIO(contenido),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(nombre_archivo)}"},
    )


@router.post("/{id}/anexos", response_model=AnexoContratoOut, status_code=201,
             dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN", "RRHH"))])
async def crear_anexo(id: int, data: AnexoContratoCreate, db: AsyncSession = Depends(get_db)):
    contrato = await _get_contrato_or_404(id, db)
    empleado = await db.get(Empleado, contrato.id_empleado)
    tipo_anexo = await db.get(TipoAnexo, data.id_tipo_anexo)
    if tipo_anexo is None:
        raise HTTPException(400, "Tipo de anexo no encontrado")

    payload = data.model_dump()

    if tipo_anexo.codigo == "PRORROGA_PLAZO":
        ya_prorrogado = (await db.execute(
            select(AnexoContrato)
            .join(TipoAnexo, TipoAnexo.id == AnexoContrato.id_tipo_anexo)
            .where(AnexoContrato.id_contrato == id, TipoAnexo.codigo == "PRORROGA_PLAZO")
        )).scalar_one_or_none() is not None
        if ya_prorrogado:
            raise HTTPException(400, "Este contrato ya tiene una prórroga registrada. Un contrato a plazo fijo solo puede prorrogarse una vez; el siguiente anexo debe ser de Conversión a Indefinido.")
        if not data.nueva_fecha_termino:
            raise HTTPException(400, "Debe indicar el plazo de la prórroga")
        payload["valor_anterior"] = {"fecha_termino_pactada": contrato.fecha_termino_pactada.isoformat() if contrato.fecha_termino_pactada else None}
        payload["valor_nuevo"] = {"fecha_termino_pactada": data.nueva_fecha_termino.isoformat()}

    elif tipo_anexo.codigo == "CONV_INDEFINIDO":
        tipo_indefinido = (await db.execute(select(TipoContrato).where(TipoContrato.codigo == "INDEFINIDO"))).scalar_one_or_none()
        if tipo_indefinido is None:
            raise HTTPException(500, "No está configurado el tipo de contrato Indefinido")
        payload["valor_anterior"] = {"id_tipo_contrato": contrato.id_tipo_contrato}
        payload["valor_nuevo"] = {"id_tipo_contrato": tipo_indefinido.id}
        empleado.id_tipo_contrato = tipo_indefinido.id

    elif tipo_anexo.codigo == "MOD_REMUNER":
        # Solo actualiza el perfil del trabajador; el contrato no se modifica.
        if not data.nuevo_sueldo:
            raise HTTPException(400, "Debe indicar el nuevo sueldo bruto")
        payload["valor_anterior"] = {"sueldo_bruto": str(contrato.sueldo_bruto)}
        payload["valor_nuevo"] = {"sueldo_bruto": str(data.nuevo_sueldo)}
        empleado.sueldo_base = data.nuevo_sueldo

    elif tipo_anexo.codigo == "MOD_CARGO":
        if not data.id_nuevo_cargo:
            raise HTTPException(400, "Debe indicar el nuevo cargo")
        nuevo_cargo = await db.get(Cargo, data.id_nuevo_cargo)
        if nuevo_cargo is None or nuevo_cargo.id_empresa != empleado.id_empresa:
            raise HTTPException(400, "El cargo indicado no pertenece a la misma empresa del trabajador")
        payload["valor_anterior"] = {"id_cargo": contrato.id_cargo}
        payload["valor_nuevo"] = {"id_cargo": nuevo_cargo.id}
        payload["nuevo_cargo"] = nuevo_cargo.nombre
        empleado.id_cargo = nuevo_cargo.id

    elif tipo_anexo.codigo == "TRASLADO":
        if not data.id_nueva_obra:
            raise HTTPException(400, "Debe indicar la obra de destino")
        nueva_obra = await db.get(Obra, data.id_nueva_obra)
        if nueva_obra is None or nueva_obra.id_empresa != empleado.id_empresa:
            raise HTTPException(400, "La obra indicada no pertenece a la misma empresa del trabajador")
        id_origen = (data.valor_anterior or {}).get("id_obra") or contrato.id_obra
        if id_origen:
            obra_origen = await db.get(Obra, int(id_origen))
            if obra_origen is None or obra_origen.id_empresa != empleado.id_empresa:
                raise HTTPException(400, "La obra de origen no pertenece a la misma empresa del trabajador")
            id_origen = obra_origen.id
        if nueva_obra.id == id_origen:
            raise HTTPException(400, "La obra de destino debe ser distinta de la obra de origen")
        payload["valor_anterior"] = {"id_obra": id_origen}
        payload["valor_nuevo"] = {"id_obra": nueva_obra.id}
        empleado.id_obra = nueva_obra.id

    anexo = AnexoContrato(id_contrato=id, id_empleado=contrato.id_empleado, id_empresa=empleado.id_empresa, **payload)
    db.add(anexo)
    await db.commit()
    await db.refresh(anexo)
    return anexo


# ---- Documentos ----
@router.get("/{id}/documentos", response_model=List[ContratoDocumentoOut])
async def listar_documentos(id: int, db: AsyncSession = Depends(get_db)):
    await _get_contrato_or_404(id, db)
    result = await db.execute(select(ContratoDocumento).where(ContratoDocumento.id_contrato == id))
    return result.scalars().all()


@router.post("/{id}/documentos", response_model=ContratoDocumentoOut, status_code=201,
             dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN", "RRHH"))])
async def crear_documento(id: int, data: ContratoDocumentoCreate, db: AsyncSession = Depends(get_db),
                           usuario=Depends(get_current_user)):
    contrato = await _get_contrato_or_404(id, db)
    empleado = await db.get(Empleado, contrato.id_empleado)
    documento = ContratoDocumento(id_contrato=id, id_empresa=empleado.id_empresa, id_usuario_carga=usuario.id, **data.model_dump())
    db.add(documento)
    await db.commit()
    await db.refresh(documento)
    return documento


# ---- Requisitos de ingreso a obra ----
@router.get("/{id}/requisitos-obra", response_model=List[ContratoRequisitoObraOut])
async def listar_requisitos_obra(id: int, db: AsyncSession = Depends(get_db)):
    await _get_contrato_or_404(id, db)
    result = await db.execute(select(ContratoRequisitoObra).where(ContratoRequisitoObra.id_contrato == id))
    return result.scalars().all()


@router.post("/{id}/requisitos-obra", response_model=ContratoRequisitoObraOut, status_code=201,
             dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN", "RRHH"))])
async def crear_requisito_obra(id: int, data: ContratoRequisitoObraCreate, db: AsyncSession = Depends(get_db)):
    contrato = await _get_contrato_or_404(id, db)
    empleado = await db.get(Empleado, contrato.id_empleado)
    requisito = ContratoRequisitoObra(id_contrato=id, id_empresa=empleado.id_empresa, **data.model_dump())
    db.add(requisito)
    await db.commit()
    await db.refresh(requisito)
    return requisito


@router.patch("/requisitos-obra/{id}", response_model=ContratoRequisitoObraOut,
              dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN", "RRHH"))])
async def actualizar_requisito_obra(id: int, data: ContratoRequisitoObraUpdate, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(ContratoRequisitoObra).where(ContratoRequisitoObra.id == id))
    requisito = result.scalar_one_or_none()
    if requisito is None:
        raise HTTPException(404, "Requisito de obra no encontrado")
    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(requisito, field, value)
    await db.commit()
    await db.refresh(requisito)
    return requisito


# ---- Entrega de EPP ----
@router.get("/{id}/entregas-epp", response_model=List[EntregaEppOut])
async def listar_entregas_epp(id: int, db: AsyncSession = Depends(get_db)):
    await _get_contrato_or_404(id, db)
    result = await db.execute(
        select(EntregaEpp).where(EntregaEpp.id_contrato == id).order_by(EntregaEpp.fecha_entrega.desc())
    )
    return result.scalars().all()


@router.get("/{id}/entregas-epp/siguiente-folio")
async def siguiente_folio_epp(id: int, db: AsyncSession = Depends(get_db)):
    contrato = await _get_contrato_or_404(id, db)
    empleado = await db.get(Empleado, contrato.id_empleado)
    result = await db.execute(
        select(func.count()).select_from(EntregaEpp).where(EntregaEpp.id_empresa == empleado.id_empresa)
    )
    count = result.scalar() or 0
    return {"folio": f"{count + 1:03d}"}


@router.post("/{id}/entregas-epp", response_model=EntregaEppOut, status_code=201,
             dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN", "RRHH"))])
async def crear_entrega_epp(id: int, data: EntregaEppCreate, db: AsyncSession = Depends(get_db)):
    contrato = await _get_contrato_or_404(id, db)
    empleado = await db.get(Empleado, contrato.id_empleado)
    entrega = EntregaEpp(id_contrato=id, id_empresa=empleado.id_empresa, **data.model_dump())
    db.add(entrega)
    await db.commit()
    await db.refresh(entrega)
    return entrega


@router.get("/{id}/entregas-epp/{epp_id}/word")
async def descargar_epp_word(id: int, epp_id: int, db: AsyncSession = Depends(get_db)):
    contrato = await _get_contrato_or_404(id, db)
    entrega = await db.get(EntregaEpp, epp_id)
    if not entrega or entrega.id_contrato != id:
        raise HTTPException(404, "Entrega de EPP no encontrada")

    empleado = await db.get(Empleado, contrato.id_empleado)
    empresa  = await db.get(Empresa, empleado.id_empresa)

    id_cargo = contrato.id_cargo or empleado.id_cargo
    cargo = await db.get(Cargo, id_cargo) if id_cargo else None
    docx_bytes = generar_epp_docx(empresa=empresa, empleado=empleado, entrega=entrega,
                                  cargo_nombre=cargo.nombre if cargo else "")
    fname  = _fname(f"Entrega EPP Folio {entrega.folio or epp_id}", empleado, entrega.fecha_entrega)

    return StreamingResponse(
        io.BytesIO(docx_bytes),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


# ---- Reglamento Interno ----
@router.get("/{id}/reglamento-interno/word")
async def descargar_reglamento_word(id: int, fecha_entrega: Optional[date] = None, db: AsyncSession = Depends(get_db)):
    contrato = await _get_contrato_or_404(id, db)
    empleado = await db.get(Empleado, contrato.id_empleado)
    empresa  = await db.get(Empresa, empleado.id_empresa)
    cargo    = await db.get(Cargo, empleado.id_cargo) if empleado.id_cargo else None

    from datetime import date as date_today
    docx_bytes = generar_reglamento_docx(
        empresa       = empresa,
        empleado      = empleado,
        fecha_entrega = fecha_entrega or date_today.today(),
        cargo_nombre  = cargo.nombre if cargo else "",
    )
    fname  = _fname("Reglamento Interno", empleado, fecha_entrega or date.today())

    return StreamingResponse(
        io.BytesIO(docx_bytes),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


# ---- Certificado de Antigüedad ----
@router.get("/{id}/certificado-antiguedad/word")
async def descargar_certificado_antiguedad_word(
    id: int,
    ciudad: str = "Santiago",
    fecha_emision: Optional[date] = None,
    firmante_nombre: Optional[str] = None,
    firmante_cargo: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    contrato = await _get_contrato_or_404(id, db)
    empleado = await db.get(Empleado, contrato.id_empleado)
    empresa  = await db.get(Empresa, empleado.id_empresa)
    tipo_c   = await db.get(TipoContrato, contrato.id_tipo_contrato) if contrato.id_tipo_contrato else None

    from datetime import date as date_today
    docx_bytes = generar_certificado_antiguedad_docx(
        nombre          = f"{empleado.nombres} {empleado.apellido_paterno} {empleado.apellido_materno or ''}".strip(),
        rut_empleado    = empleado.rut or "",
        cargo           = (await db.get(Cargo, empleado.id_cargo)).nombre if empleado.id_cargo else "",
        fecha_ingreso   = contrato.fecha_inicio,
        tipo_contrato   = tipo_c.codigo if tipo_c else "INDEFINIDO",
        empresa_nombre  = empresa.razon_social or empresa.nombre_fantasia or "",
        empresa_rut     = empresa.rut or "",
        ciudad          = ciudad,
        fecha_emision   = fecha_emision or date_today.today(),
        empresa         = empresa,
        vigente         = contrato.estado == "vigente",
        fecha_termino   = contrato.fecha_termino_real,
        firmante_nombre = firmante_nombre,
        firmante_cargo  = firmante_cargo,
    )
    fname  = _fname("Certificado Antiguedad", empleado, fecha_emision or date.today())
    return StreamingResponse(
        io.BytesIO(docx_bytes),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


# ---- Pactos de horas extra ----
@router.get("/{id}/pactos-horas-extra", response_model=List[PactoHorasExtraOut])
async def listar_pactos_horas_extra(id: int, db: AsyncSession = Depends(get_db)):
    await _get_contrato_or_404(id, db)
    result = await db.execute(select(PactoHorasExtra).where(PactoHorasExtra.id_contrato == id))
    return result.scalars().all()


@router.post("/{id}/pactos-horas-extra", response_model=PactoHorasExtraOut, status_code=201,
             dependencies=[Depends(require_roles("SUPERADMIN", "ADMIN", "RRHH"))])
async def crear_pacto_horas_extra(id: int, data: PactoHorasExtraCreate, db: AsyncSession = Depends(get_db)):
    contrato = await _get_contrato_or_404(id, db)
    empleado = await db.get(Empleado, contrato.id_empleado)
    pacto = PactoHorasExtra(id_contrato=id, id_empresa=empleado.id_empresa, **data.model_dump())
    db.add(pacto)
    await db.commit()
    await db.refresh(pacto)
    return pacto


@router.get("/{id}/pactos-horas-extra/{pacto_id}/word")
async def descargar_pacto_word(id: int, pacto_id: int, db: AsyncSession = Depends(get_db)):
    contrato = await _get_contrato_or_404(id, db)
    pacto    = await db.get(PactoHorasExtra, pacto_id)
    if not pacto or pacto.id_contrato != id:
        raise HTTPException(404, "Pacto no encontrado")
    empleado = await db.get(Empleado, contrato.id_empleado)
    empresa  = await db.get(Empresa, empleado.id_empresa)
    cargo    = await db.get(Cargo, empleado.id_cargo) if empleado.id_cargo else None

    docx_bytes = generar_pacto_horas_extra_docx(
        empresa      = empresa,
        empleado     = empleado,
        contrato     = contrato,
        pacto        = pacto,
        cargo_nombre = cargo.nombre if cargo else "",
    )
    fname  = _fname("Pacto Horas Extra", empleado, pacto.fecha_inicio)
    return StreamingResponse(
        io.BytesIO(docx_bytes),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


# ---- Carta de Amonestación ----
@router.get("/{id}/amonestacion/word")
async def descargar_amonestacion_word(
    id: int,
    motivo: str = "",
    descripcion: str = "",
    fecha: Optional[date] = None,
    db: AsyncSession = Depends(get_db),
):
    contrato = await _get_contrato_or_404(id, db)
    empleado = await db.get(Empleado, contrato.id_empleado)
    empresa  = await db.get(Empresa, empleado.id_empresa)
    cargo    = await db.get(Cargo, empleado.id_cargo) if empleado.id_cargo else None

    from datetime import date as date_today
    docx_bytes = generar_amonestacion_docx(
        empresa      = empresa,
        empleado     = empleado,
        motivo       = motivo,
        descripcion  = descripcion,
        fecha        = fecha or date_today.today(),
        cargo_nombre = cargo.nombre if cargo else "",
    )
    fname = _fname("Carta Amonestacion", empleado, fecha or date.today())
    return StreamingResponse(
        io.BytesIO(docx_bytes),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


# ---- Carta de Despido ----
@router.get("/{id}/carta-despido/word")
async def descargar_carta_despido_word(
    id: int,
    causal_codigo: str,
    fecha_termino: date,
    fecha_emision: Optional[date] = None,
    aviso_con_30_dias: bool = False,
    incluye_gratificacion: bool = False,
    remun_pendiente_procede: bool = True,
    colacion_mensual: int = 0,
    movilizacion_mensual: int = 0,
    dias_vacaciones_tomados: float = 0,
    anticipo: int = 0,
    descripcion_adicional: str = "",
    db: AsyncSession = Depends(get_db),
):
    contrato = await _get_contrato_or_404(id, db)
    empleado = await db.get(Empleado, contrato.id_empleado)
    empresa  = await db.get(Empresa, empleado.id_empresa)
    cargo    = await db.get(Cargo, empleado.id_cargo) if empleado.id_cargo else None

    from math import floor
    from decimal import Decimal

    sueldo = Decimal(str(contrato.sueldo_bruto or 0))
    colacion = Decimal(str(colacion_mensual))
    movilizacion = Decimal(str(movilizacion_mensual))

    # Días trabajados del mes en que se terminó
    dias_mes = fecha_termino.day
    monto_dias = int(sueldo / 30 * dias_mes) if remun_pendiente_procede else 0
    rem_pendiente = int((colacion + movilizacion) / 30 * dias_mes) if remun_pendiente_procede else 0

    # Gratificación mensual
    if incluye_gratificacion:
        from app.services.indicadores import asegurar_indicadores, obtener_valor_periodo
        periodo_actual = fecha_termino.strftime("%Y-%m")
        try:
            await asegurar_indicadores(db, periodo_actual)
            val = await obtener_valor_periodo(db, periodo_actual)
            tope_mensual = Decimal(str(val.tope_gratificacion)) if val else Decimal("213354")
            sueldo_minimo = Decimal(str(val.sueldo_minimo)) if val else Decimal("553553")
        except Exception:
            tope_mensual = Decimal("213354")
            sueldo_minimo = Decimal("553553")
        sueldo = max(sueldo, sueldo_minimo)
        gratif_mensual = min(sueldo * Decimal("0.25"), tope_mensual)
    else:
        # Aplicar piso de sueldo mínimo aunque no haya gratificación
        from app.services.indicadores import asegurar_indicadores, obtener_valor_periodo
        periodo_actual = fecha_termino.strftime("%Y-%m")
        try:
            await asegurar_indicadores(db, periodo_actual)
            val = await obtener_valor_periodo(db, periodo_actual)
            sueldo_minimo = Decimal(str(val.sueldo_minimo)) if val else Decimal("553553")
        except Exception:
            sueldo_minimo = Decimal("553553")
        sueldo = max(sueldo, sueldo_minimo)
        gratif_mensual = Decimal("0")

    gratif_dia = int(gratif_mensual / 30 * dias_mes) if remun_pendiente_procede else 0

    # Imponible días = sueldo proporcional + gratif proporcional (combinados, igual que frontend)
    monto_dias_imponible = monto_dias + gratif_dia

    # Descuentos legales sobre imponible días
    TASA_SALUD = 0.07   # Art. 85 Ley 18.469 — tasa legal fija
    TASA_AFC   = 0.006  # Ley 19.728 Art. 5 — contrato indefinido trabajador
    from app.models.rrhh import AFP as AFPModel
    afp_obj = await db.get(AFPModel, empleado.id_afp) if empleado.id_afp else None
    tasa_afp = float(afp_obj.tasa) if afp_obj else 0.1144
    desc_afp   = int(monto_dias_imponible * tasa_afp)
    desc_salud = int(monto_dias_imponible * TASA_SALUD)
    desc_afc   = int(monto_dias_imponible * TASA_AFC)

    # Base para indemnizaciones = sueldo + gratif + colación + movilización
    base_indem = sueldo + gratif_mensual + colacion + movilizacion

    # Años de servicio
    fi = contrato.fecha_inicio
    if fi:
        dias_totales = (fecha_termino - fi).days
        anos = dias_totales / 365.25
        anos_completos = floor(anos)
        if (anos - anos_completos) >= 0.5:
            anos_completos += 1
        anos_completos = min(anos_completos, 11)
    else:
        dias_totales = 0
        anos_completos = 0

    # Vacaciones proporcionales — conteo exacto de días hábiles/inhábiles con feriados reales
    # Art. 44 inciso 3° CT: en contratos de 30 días o menos, el feriado va incluido en la
    # remuneración diaria y no corresponde liquidarlo ni pagarlo por separado.
    dias_ganados_hab = 0.0; dias_pendientes_hab = 0.0; dias_calendario_vac = Decimal("0")
    if fi and (fecha_termino - fi).days > 30:
        from app.utils.feriados import calcular_dias_calendario
        from datetime import timedelta
        dias_trabajados_total = (fecha_termino - fi).days
        from decimal import ROUND_HALF_UP
        dias_ganados_hab  = float(Decimal(str(dias_trabajados_total / 30 * 1.25)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        dias_pendientes_hab = float(max(Decimal("0"), Decimal(str(dias_ganados_hab - dias_vacaciones_tomados)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)))
        fecha_post_despido = fecha_termino + timedelta(days=1)
        dias_calendario_vac, _ = calcular_dias_calendario(fecha_post_despido, Decimal(str(dias_pendientes_hab)))
        valor_dia_vac = sueldo / Decimal("30")
        vac_prop = int((valor_dia_vac * dias_calendario_vac).quantize(Decimal("1")))
    else:
        vac_prop = 0

    causal_info = CAUSALES_DESPIDO.get(causal_codigo, ("", causal_codigo, False, False))
    _, _, tiene_indem, tiene_aviso = causal_info
    indem_anos = int(base_indem * anos_completos) if tiene_indem else 0
    aviso_calculado = int(base_indem) if (tiene_aviso and not aviso_con_30_dias) else 0

    # Indemnización por tiempo servido — Art. 163 inciso 3° CT (Ley 21.122)
    # Solo Art. 159 N°5 (conclusión obra), y solo si el contrato estuvo vigente
    # 1 mes o más; por eso meses_enteros debe ser al menos 1 antes de sumar la fracción.
    if causal_codigo == "159_5" and fi and dias_totales >= 30:
        meses = dias_totales / 30.4375
        meses_enteros = floor(meses)
        fraccion = meses - meses_enteros
        meses_con_fraccion = meses_enteros + (1 if fraccion * 30.4375 > 15 else 0)
        indem_tiempo_servido = int(base_indem / 30 * Decimal("2.5") * meses_con_fraccion)
    else:
        indem_tiempo_servido = 0

    docx_bytes = generar_carta_despido_docx(
        empresa                    = empresa,
        empleado                   = empleado,
        contrato                   = contrato,
        causal_codigo              = causal_codigo,
        fecha_termino              = fecha_termino,
        fecha_emision              = fecha_emision or fecha_termino,
        cargo_nombre               = cargo.nombre if cargo else "",
        dias_trabajados_mes        = dias_mes,
        monto_dias_trabajados      = monto_dias_imponible,
        vacaciones_proporcionales  = vac_prop,
        indemnizacion_anos         = indem_anos,
        aviso_previo               = aviso_calculado,
        indem_tiempo_servido       = indem_tiempo_servido,
        gratificacion              = gratif_dia,
        rem_pendiente              = rem_pendiente,
        anos_servicio              = anos_completos,
        descripcion_adicional      = descripcion_adicional,
        desc_afp                   = desc_afp,
        desc_salud                 = desc_salud,
        desc_afc                   = desc_afc,
        tasa_afp                   = tasa_afp,
        dias_ganados_vac           = dias_ganados_hab if fi else 0,
        dias_tomados_vac           = float(dias_vacaciones_tomados),
        anticipo                   = max(0, anticipo),
        dias_pendientes_vac        = dias_pendientes_hab if fi else 0,
        dias_calendario_vac        = float(dias_calendario_vac) if fi else 0,
        dias_inhabiles_vac         = float(dias_calendario_vac - Decimal(str(dias_pendientes_hab))) if fi else 0,
    )
    fname = _fname("Carta Despido", empleado, fecha_termino)
    return StreamingResponse(
        io.BytesIO(docx_bytes),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )

# ---- Finiquito ----
@router.get("/{id}/finiquito/word")
async def descargar_finiquito_word(
    id: int,
    causal_codigo: str,
    fecha_termino: date,
    fecha_emision: Optional[date] = None,
    aviso_con_30_dias: bool = False,
    incluye_gratificacion: bool = False,
    remun_pendiente_procede: bool = True,
    colacion_mensual: int = 0,
    movilizacion_mensual: int = 0,
    dias_vacaciones_tomados: float = 0,
    anticipo: int = 0,
    descripcion_adicional: str = "",
    db: AsyncSession = Depends(get_db),
):
    """
    Genera el Finiquito de Contrato de Trabajo (documento legal con cláusulas,
    ministro de fe y firmas). Reutiliza la misma lógica de cálculo que la
    Carta de Despido para garantizar montos idénticos.
    """
    from math import floor
    from decimal import Decimal
    import io as _io

    contrato = await _get_contrato_or_404(id, db)
    empleado = await db.get(Empleado, contrato.id_empleado)
    empresa  = await db.get(Empresa, empleado.id_empresa) if empleado else None
    cargo    = await db.get(Cargo, empleado.id_cargo) if (empleado and empleado.id_cargo) else None

    if not empresa or not empleado:
        raise HTTPException(status_code=400, detail="Contrato sin empresa o trabajador")

    sueldo       = Decimal(str(contrato.sueldo_bruto or 0))
    colacion     = Decimal(str(colacion_mensual))
    movilizacion = Decimal(str(movilizacion_mensual))

    # Aplicar piso sueldo mínimo legal
    from app.services.indicadores import asegurar_indicadores, obtener_valor_periodo
    periodo_actual = fecha_termino.strftime("%Y-%m")
    try:
        await asegurar_indicadores(db, periodo_actual)
        val = await obtener_valor_periodo(db, periodo_actual)
        sueldo_minimo = Decimal(str(val.sueldo_minimo)) if val else Decimal("553553")
        tope_mensual  = Decimal(str(val.tope_gratificacion)) if val else Decimal("213354")
    except Exception:
        sueldo_minimo = Decimal("553553")
        tope_mensual  = Decimal("213354")
    sueldo = max(sueldo, sueldo_minimo)

    dias_mes = fecha_termino.day
    monto_dias    = int(sueldo / 30 * dias_mes) if remun_pendiente_procede else 0
    rem_pendiente = int((colacion + movilizacion) / 30 * dias_mes) if remun_pendiente_procede else 0

    if incluye_gratificacion:
        gratif_mensual = min(sueldo * Decimal("0.25"), tope_mensual)
    else:
        gratif_mensual = Decimal("0")

    gratif_dia          = int(gratif_mensual / 30 * dias_mes) if remun_pendiente_procede else 0
    monto_dias_imponible = monto_dias + gratif_dia

    TASA_SALUD = 0.07
    TASA_AFC   = 0.006
    from app.models.rrhh import AFP as AFPModel
    afp_obj  = await db.get(AFPModel, empleado.id_afp) if empleado.id_afp else None
    tasa_afp = float(afp_obj.tasa) if afp_obj else 0.1144
    desc_afp   = int(monto_dias_imponible * tasa_afp)
    desc_salud = int(monto_dias_imponible * TASA_SALUD)
    desc_afc   = int(monto_dias_imponible * TASA_AFC)
    neto_dias  = monto_dias_imponible - desc_afp - desc_salud - desc_afc

    base_indem = sueldo + gratif_mensual + colacion + movilizacion
    fi = contrato.fecha_inicio
    if fi:
        dias_totales  = (fecha_termino - fi).days
        anos          = dias_totales / 365.25
        anos_completos = floor(anos)
        if (anos - anos_completos) >= 0.5:
            anos_completos += 1
        anos_completos = min(anos_completos, 11)
    else:
        dias_totales   = 0
        anos_completos = 0

    # Vacaciones proporcionales — conteo exacto de días hábiles/inhábiles con feriados reales
    # Art. 44 inciso 3° CT: en contratos de 30 días o menos, el feriado va incluido en la
    # remuneración diaria y no corresponde liquidarlo ni pagarlo por separado.
    dias_ganados_hab = 0.0; dias_pendientes_hab = 0.0; dias_calendario_vac = Decimal("0")
    if fi and (fecha_termino - fi).days > 30:
        from app.utils.feriados import calcular_dias_calendario
        from datetime import timedelta
        dias_trabajados_total = (fecha_termino - fi).days
        from decimal import ROUND_HALF_UP
        dias_ganados_hab  = float(Decimal(str(dias_trabajados_total / 30 * 1.25)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        dias_pendientes_hab = float(max(Decimal("0"), Decimal(str(dias_ganados_hab - dias_vacaciones_tomados)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)))
        fecha_post_despido = fecha_termino + timedelta(days=1)
        dias_calendario_vac, _ = calcular_dias_calendario(fecha_post_despido, Decimal(str(dias_pendientes_hab)))
        valor_dia_vac = sueldo / Decimal("30")
        vac_prop = int((valor_dia_vac * dias_calendario_vac).quantize(Decimal("1")))
    else:
        vac_prop = 0

    causal_info = CAUSALES_DESPIDO.get(causal_codigo, ("", causal_codigo, False, False))
    _, _, tiene_indem, tiene_aviso = causal_info
    indem_anos     = int(base_indem * anos_completos) if tiene_indem else 0
    aviso_calculado = int(base_indem) if (tiene_aviso and not aviso_con_30_dias) else 0

    # Indemnización por tiempo servido — Art. 163 inciso 3° CT (Ley 21.122)
    # Solo si el contrato estuvo vigente 1 mes o más (dias_tot >= 30).
    if causal_codigo == "159_5" and fi:
        from math import floor as _floor
        dias_tot = (fecha_termino - fi).days
        if dias_tot >= 30:
            meses_raw = dias_tot / 30.4375
            meses_ent = _floor(meses_raw)
            meses_con_frac = meses_ent + (1 if (meses_raw - meses_ent) * 30.4375 > 15 else 0)
            indem_tiempo_servido = int(base_indem / 30 * Decimal("2.5") * meses_con_frac)
        else:
            indem_tiempo_servido = 0
    else:
        indem_tiempo_servido = 0

    docx_bytes = generar_finiquito_docx(
        empresa              = empresa,
        empleado             = empleado,
        contrato             = contrato,
        causal_codigo        = causal_codigo,
        fecha_termino        = fecha_termino,
        fecha_emision        = fecha_emision or fecha_termino,
        cargo_nombre         = cargo.nombre if cargo else "",
        ciudad               = empresa.ciudad or "Santiago",
        monto_dias_trabajados = monto_dias_imponible,
        neto_dias            = neto_dias,
        rem_pendiente        = rem_pendiente,
        vacaciones_proporcionales = vac_prop,
        indemnizacion_anos   = indem_anos,
        aviso_previo         = aviso_calculado,
        indem_tiempo_servido = indem_tiempo_servido,
        anos_servicio        = anos_completos,
        gratificacion        = gratif_dia,
        dias_trabajados_mes  = dias_mes,
        desc_afp             = desc_afp,
        desc_salud           = desc_salud,
        desc_afc             = desc_afc,
        tasa_afp             = tasa_afp,
        descripcion_adicional = descripcion_adicional,
        dias_ganados_vac     = dias_ganados_hab if fi else 0,
        dias_tomados_vac     = float(dias_vacaciones_tomados),
        anticipo             = max(0, anticipo),
        dias_pendientes_vac  = dias_pendientes_hab if fi else 0,
        dias_calendario_vac  = float(dias_calendario_vac) if fi else 0,
        dias_inhabiles_vac   = float(dias_calendario_vac - Decimal(str(dias_pendientes_hab))) if fi else 0,
    )

    # Persistir causal + montos para la carga masiva de finiquitos a la DT
    contrato.causal_despido_codigo = causal_codigo
    fdt = await db.scalar(select(FiniquitoDT).where(FiniquitoDT.id_contrato == contrato.id))
    if fdt is None:
        fdt = FiniquitoDT(id_contrato=contrato.id)
        db.add(fdt)
    fdt.causal_codigo = causal_codigo
    fdt.fecha_termino = fecha_termino
    fdt.cantidad_dias_vacaciones = Decimal(str(dias_pendientes_hab)) if fi else Decimal("0")
    fdt.indemnizacion_feriado = Decimal(str(vac_prop))
    fdt.indemnizacion_aviso_previo = Decimal(str(aviso_calculado))
    fdt.indemnizacion_servicio = Decimal(str(indem_anos))
    fdt.indemnizacion_articulo_163 = Decimal(str(indem_tiempo_servido))
    fdt.remuneracion_pendiente = Decimal(str(rem_pendiente))
    fdt.gratificaciones = Decimal(str(gratif_dia))
    fdt.descuento_seguridad_social = Decimal(str(desc_afp + desc_salud))
    fdt.descuento_impuestos = Decimal("0")
    # ticket_dt/fecha_exportado se dejan intactos si ya existían (re-generar el
    # Word no debe reabrir un finiquito ya exportado a la DT)
    await db.commit()

    fname = _fname("Finiquito", empleado, fecha_termino)
    return StreamingResponse(
        _io.BytesIO(docx_bytes),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


# ---- Carga masiva de finiquitos a la Dirección del Trabajo (DT) ----
@router.get("/obra/{id_obra}/finiquitos-dt-pendientes")
async def listar_finiquitos_dt_pendientes(
    id_obra: int,
    db: AsyncSession = Depends(get_db),
):
    """Lista los contratos finiquitados de la obra que aún no se han exportado
    (ticket_dt IS NULL), para que el frontend muestre un checklist de selección."""
    rows = (await db.execute(
        select(FiniquitoDT, Contrato, Empleado)
        .join(Contrato, Contrato.id == FiniquitoDT.id_contrato)
        .join(Empleado, Empleado.id == Contrato.id_empleado)
        .where(Contrato.id_obra == id_obra, FiniquitoDT.ticket_dt.is_(None))
    )).all()
    return [
        {
            "id_contrato": contrato.id,
            "numero_contrato": contrato.numero_contrato,
            "nombre": f"{empleado.nombres} {empleado.apellido_paterno} {empleado.apellido_materno or ''}".strip(),
            "rut": empleado.rut,
            "fecha_termino": fdt.fecha_termino.isoformat(),
            "causal_codigo": fdt.causal_codigo,
        }
        for fdt, contrato, empleado in rows
    ]


@router.get("/obra/{id_obra}/finiquitos-dt-csv")
async def descargar_finiquitos_dt_csv(
    id_obra: int,
    ticket: str,
    ids_contrato: Optional[List[int]] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """
    Genera el CSV de carga masiva de Finiquito Laboral Electrónico (formato
    oficial DT, 48 columnas) para los finiquitos de esta obra que aún no han
    sido exportados en un ticket anterior, y los marca como exportados con
    el ticket indicado. Si se envía ids_contrato, exporta solo esos contratos
    (deben seguir pendientes de exportar); si no, exporta todos los pendientes.
    """
    import csv as _csv
    from app.services.dt_finiquito_codigos import (
        CAUSAL_FINIQUITO_DT, region_a_codigo_dt, comuna_a_codigo_dt,
        banco_a_codigo_dt, tipo_cuenta_a_codigo_dt,
    )

    obra = await db.get(Obra, id_obra)
    if not obra:
        raise HTTPException(status_code=404, detail="Obra no encontrada")

    condiciones = [Contrato.id_obra == id_obra, FiniquitoDT.ticket_dt.is_(None)]
    if ids_contrato:
        condiciones.append(Contrato.id.in_(ids_contrato))

    rows = (await db.execute(
        select(FiniquitoDT, Contrato, Empleado, Empresa)
        .join(Contrato, Contrato.id == FiniquitoDT.id_contrato)
        .join(Empleado, Empleado.id == Contrato.id_empleado)
        .join(Empresa, Empresa.id == Empleado.id_empresa)
        .where(*condiciones)
    )).all()

    if not rows:
        raise HTTPException(status_code=400, detail="No hay finiquitos pendientes de exportar para esta selección")

    region_codigo = region_a_codigo_dt(obra.region or "")
    comuna_codigo = comuna_a_codigo_dt(obra.comuna or "")
    if region_codigo is None or comuna_codigo is None:
        raise HTTPException(
            status_code=400,
            detail=f"No se pudo mapear región/comuna de la obra '{obra.nombre}' ('{obra.region}' / '{obra.comuna}') a los códigos de la DT",
        )

    header = [
        "RutEmpresa", "RutTrabajador", "FechaInicioContrato", "FechaTerminoContrato",
        "DeclaraNotificacionRetencionAlimento", "CausalFiniquitoId", "Funciones",
        "RegionTrabajoId", "ComunaId", "LugarPrestacionServiciosDireccion",
        "CantidadDiasVacaciones", "IndemnizacionFeriado", "IndemnizacionAvisoPrevio",
        "IndemnizacionServicio", "IndemnizacionOtras", "IndemnizacionArticulo163",
        "remuneracionPendiente", "Gratificaciones", "Bonos", "HorasExtraordinarias",
        "Aguinaldo", "SemanaCorrida", "ComisionOParticipacion", "Movilizacion",
        "Colacion", "PerdidaCaja", "DesgasteHerramientas", "Viaticos",
        "AsignacionesFamiliares", "DescuentoSeguridadSocial", "DescuentoImpuestos",
        "DescuentoAfc", "DescuentoAnticipado", "DescuentoIndemnizacion",
        "DescuentoPension", "DescuentoCajaCompensacion", "PrestamoAdeudado",
        "AnticipoSueldo", "VacacionesAnticipadas", "Email", "CodigoComunaPersonal",
        "CallePersonal", "NumeroPersonal", "DepartamentoBlockPersonal", "Telefono",
        "CuentaTransferencia", "BancoId", "TipoCuentaId",
    ]

    exportados = []
    buf = io.StringIO()
    writer = _csv.writer(buf)
    writer.writerow(header)
    for fdt, contrato, empleado, empresa in rows:
        causal_dt = CAUSAL_FINIQUITO_DT.get(fdt.causal_codigo)
        if causal_dt is None:
            raise HTTPException(
                status_code=400,
                detail=f"Causal '{fdt.causal_codigo}' del contrato {contrato.id} no tiene mapeo a la DT",
            )
        comuna_personal_codigo = comuna_a_codigo_dt(empleado.comuna or "") or ""
        banco_codigo = banco_a_codigo_dt(empleado.banco or "") or ""
        tipo_cuenta_codigo = tipo_cuenta_a_codigo_dt(empleado.tipo_cuenta or "") or ""
        writer.writerow([
            (empresa.rut or "").replace(".", ""),
            (empleado.rut or "").replace(".", ""),
            contrato.fecha_inicio.strftime("%d-%m-%Y") if contrato.fecha_inicio else "",
            fdt.fecha_termino.strftime("%d-%m-%Y"),
            "No",  # DeclaraNotificacionRetencionAlimento — sin fuente de datos; requiere confirmación manual
            causal_dt,
            "",  # Funciones
            region_codigo, comuna_codigo, obra.direccion or "",
            int(fdt.cantidad_dias_vacaciones or 0),
            int(fdt.indemnizacion_feriado or 0),
            int(fdt.indemnizacion_aviso_previo or 0),
            int(fdt.indemnizacion_servicio or 0),
            0,  # IndemnizacionOtras
            int(fdt.indemnizacion_articulo_163 or 0),
            int(fdt.remuneracion_pendiente or 0),
            int(fdt.gratificaciones or 0),
            0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,  # Bonos..AsignacionesFamiliares
            int(fdt.descuento_seguridad_social or 0),
            int(fdt.descuento_impuestos or 0),
            0,  # DescuentoAfc — siempre 0, la DT lo calcula
            0, 0, 0, 0,  # DescuentoAnticipado..DescuentoCajaCompensacion
            0, 0, 0,  # PrestamoAdeudado..VacacionesAnticipadas
            empleado.email_personal or empleado.email_corporativo or "",
            comuna_personal_codigo,
            empleado.direccion or "", "", "",
            empleado.telefono or "",
            empleado.numero_cuenta or "",
            banco_codigo,
            tipo_cuenta_codigo,
        ])
        fdt.ticket_dt = ticket
        fdt.fecha_exportado = func.now()
        exportados.append(contrato.id)

    await db.commit()

    fname = f"FiniquitosDT_{obra.nombre}_{ticket}.csv".replace(" ", "_")
    return StreamingResponse(
        io.BytesIO(buf.getvalue().encode("utf-8-sig")),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )
