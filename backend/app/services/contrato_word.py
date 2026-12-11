import base64
import io
import re
from datetime import date

from docx import Document
from docx.shared import Pt, Cm, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_ALIGN_VERTICAL
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

MESES = [
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
]


def _set_table_light_borders(tbl, color: str = "CCCCCC"):
    """Aplica bordes grises suaves a toda la tabla vía XML."""
    tblPr = tbl._tbl.tblPr
    if tblPr is None:
        tblPr = OxmlElement("w:tblPr")
        tbl._tbl.insert(0, tblPr)
    tblBorders = OxmlElement("w:tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "4")
        el.set(qn("w:color"), color)
        tblBorders.append(el)
    existing = tblPr.find(qn("w:tblBorders"))
    if existing is not None:
        tblPr.remove(existing)
    tblPr.append(tblBorders)


def _fecha_larga(d: date | None) -> str:
    if not d:
        return ""
    return f"{d.day:02d} {MESES[d.month - 1]} {d.year}"


def _clp(valor) -> str:
    if valor is None:
        return ""
    return f"${int(valor):,}".replace(",", ".") + ".-"


def _numero_letras(n: int) -> str:
    """Convierte un entero a palabras en español (hasta 999.999.999)."""
    if n == 0:
        return "Cero"
    unidades = ["", "Un", "Dos", "Tres", "Cuatro", "Cinco", "Seis", "Siete", "Ocho", "Nueve",
                "Diez", "Once", "Doce", "Trece", "Catorce", "Quince", "Dieciséis", "Diecisiete",
                "Dieciocho", "Diecinueve"]
    decenas  = ["", "", "Veinte", "Treinta", "Cuarenta", "Cincuenta", "Sesenta", "Setenta", "Ochenta", "Noventa"]
    centenas = ["", "Cien", "Doscientos", "Trescientos", "Cuatrocientos", "Quinientos",
                "Seiscientos", "Setecientos", "Ochocientos", "Novecientos"]

    def _grupo(x: int) -> str:
        if x == 0:
            return ""
        if x == 100:
            return "Cien"
        partes = []
        c, resto = divmod(x, 100)
        if c:
            p = centenas[c]
            if c == 1 and resto:
                p = "Ciento"
            partes.append(p)
        if resto < 20:
            if resto:
                partes.append(unidades[resto])
        else:
            d, u = divmod(resto, 10)
            partes.append(decenas[d] + (f" y {unidades[u]}" if u else ""))
        return " ".join(partes)

    partes = []
    millones, resto = divmod(n, 1_000_000)
    if millones:
        palabra = "Un Millón" if millones == 1 else f"{_grupo(millones)} Millones"
        partes.append(palabra)
    miles, resto = divmod(resto, 1_000)
    if miles:
        palabra = "Mil" if miles == 1 else f"{_grupo(miles)} Mil"
        partes.append(palabra)
    if resto:
        partes.append(_grupo(resto))
    return " ".join(partes)


def _parrafo(doc, partes, bold_default=False, align=None, space_after=10):
    """partes: lista de (texto, bold) o strings sueltos (heredan bold_default)."""
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(space_after)
    p.alignment = align if align is not None else WD_ALIGN_PARAGRAPH.JUSTIFY
    for parte in partes:
        if isinstance(parte, tuple):
            texto, bold = parte
        else:
            texto, bold = parte, bold_default
        run = p.add_run(texto)
        run.bold = bold
        run.font.size = Pt(11)
    return p


def _normalizar_espacios(texto: str) -> str:
    """Colapsa tabs/espacios múltiples (ej. un Tab tecleado en un <textarea>
    que no insertó espacio real) a un solo espacio, para que el texto quede
    bien separado al concatenarlo en el Word."""
    import re
    return re.sub(r"\s+", " ", texto or "").strip()


def _logo_bytes(logo_url: str | None) -> bytes | None:
    if not logo_url or not logo_url.startswith("data:"):
        return None
    try:
        b64 = logo_url.split(",", 1)[1]
        return base64.b64decode(b64)
    except Exception:
        return None


def _linea_horario_con_colacion(linea: str) -> str:
    """'Lunes a Martes 08:00 a 13:00 horas. y de 14:00 a 18:00 horas.' ->
    'Lunes a Martes 08:00 a 13:00 hrs. y de 14:00 a 18:00 hrs. Colación 13:00 a 14:00 hrs.'
    La colación es el intervalo entre el fin del primer bloque y el inicio del segundo."""
    if "colaci" in linea.lower():
        return linea
    horas = re.findall(r"\b(\d{1,2}:\d{2})\b", linea)
    linea = re.sub(r"\bhoras\b\.?", "hrs.", linea)
    if len(horas) >= 4:
        linea = linea.rstrip(". ") + f". Colación {horas[1]} a {horas[2]} hrs."
    return linea


def generar_contrato_docx(empresa, empleado, contrato, cargo_nombre, obra, afp_nombre, isapre_nombre, tipo_contrato_codigo,
                          formato: str = "A") -> bytes:
    """formato "A" (antiguo): SEGUNDO con la facultad del art. 12 y pago el día cinco hábil.
    formato "N" (nuevo): el SEGUNDO circunscribe el lugar a la obra (texto art. 10 bis, exigido
    por algunos mandantes aunque el contrato no sea por obra) y el pago es el día cinco."""
    nuevo = (formato or "A").upper() == "N"
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)

    logo = _logo_bytes(getattr(empresa, "logo_url", None))
    if logo:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.add_run().add_picture(io.BytesIO(logo), height=Cm(1.6))

    _parrafo(doc, ["CONTRATO DE TRABAJO"], bold_default=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=14)

    nombre_completo = f"{empleado.nombres} {empleado.apellido_paterno} {empleado.apellido_materno or ''}".strip()

    _parrafo(doc, [
        f"En {empresa.ciudad or 'Santiago'}, a ", (_fecha_larga(contrato.fecha_contrato), True),
        ", entre ", (empresa.razon_social, True), ", RUT N° ", (empresa.rut, True),
        ", representado por ", (empresa.representante_legal or "", True),
        ", RUT ", (empresa.rut_representante_legal or "", True),
        f", domiciliado en {empresa.direccion or ''} comuna de {empresa.comuna or ''}, ciudad de {empresa.ciudad or ''}, correo electrónico ",
        (empresa.email or "", True),
        ' que en adelante se denominará "EL EMPLEADOR", y don/doña ', (nombre_completo, True),
        ", cédula nacional de identidad N° ", (empleado.rut, True),
        ", nacionalidad ", (empleado.nacionalidad or "Chilena", True),
        ", nacido el ", (_fecha_larga(empleado.fecha_nacimiento), True),
        ", estado civil ", (empleado.estado_civil or "", True),
        ", domiciliado en ", (empleado.direccion or "", True), ", comuna de ", (empleado.comuna or "", True),
        ", región ", (empleado.region or "", True),
        ", correo electrónico ", (empleado.email_personal or empleado.email_corporativo or "", True),
        ' en adelante "EL TRABAJADOR" se ha convenido el siguiente contrato de trabajo, en adelante el "CONTRATO":',
    ])

    _parrafo(doc, [
        ("PRIMERO: ", True),
        "El empleador contrata al Trabajador para que preste los servicios de ", (cargo_nombre or "", True),
        ", su tarea principal es la ejecución de las labores asociadas a dicho cargo, sea esta principal, "
        "complementaria o alternativa. No cumplir y no ajustarse a la pauta implica un incumplimiento grave "
        "de las obligaciones que impone el contrato.",
    ])

    if obra and nuevo:
        # Contrato por obra o faena (art. 10 bis CT): su objeto es una obra
        # específica, por lo que no cabe la cláusula de traslado del art. 12 a
        # otro sitio.
        _parrafo(doc, [
            ("SEGUNDO: ", True),
            "Los servicios serán prestados en la Obra ", (obra.nombre or "", True),
            ", ubicada en ", (obra.direccion or "", True),
            ", comuna de ", (obra.comuna or "", True),
            ", Región ", (obra.region or "", True),
            ". Atendida la naturaleza de este contrato por obra o faena, conforme al artículo 10 bis del "
            "Código del Trabajo, el lugar de prestación de los servicios queda circunscrito exclusivamente "
            "a la obra individualizada.",
        ])
    elif obra:
        _parrafo(doc, [
            ("SEGUNDO: ", True),
            "Los servicios serán prestados en la Obra ", (obra.nombre or "", True),
            ", ubicada en ", (obra.direccion or "", True),
            ", comuna de ", (obra.comuna or "", True),
            ", Región ", (obra.region or "", True),
            " sin perjuicio de la facultad del empleador de alterar, por causa justificada, la naturaleza "
            "de los servicios, o el sitio o recinto en que ellos han de prestarse, con la sola limitación "
            "de que se trate de labores similares y que el nuevo sitio o recinto quede dentro de la misma "
            "localidad o ciudad, conforme a lo señalado en el artículo 12º del Código del Trabajo.",
        ])
    else:
        lugar = ", ".join(filter(None, [
            empresa.direccion or "",
            f"comuna de {empresa.comuna}" if empresa.comuna else "",
            f"región {empresa.region}" if getattr(empresa, "region", None) else "",
        ]))
        _parrafo(doc, [
            ("SEGUNDO: ", True),
            "Los servicios serán prestados en el establecimiento ubicado en ", (lugar, True), ".",
        ])

    if contrato.horario_detalle:
        _parrafo(doc, [
            ("TERCERO: ", True),
            "La jornada de trabajo será de ", (str(contrato.horas_semanales or 42), True),
            " horas semanales, bajo jornada ", (contrato.jornada or "Completa", True),
            ", distribuidas de la siguiente manera:",
        ])
        # Cada línea del horario en su propio párrafo con sangría
        for linea in contrato.horario_detalle.splitlines():
            linea = linea.strip()
            if linea:
                if nuevo:
                    linea = _linea_horario_con_colacion(linea)
                p = doc.add_paragraph()
                p.paragraph_format.space_after = Pt(4)
                p.paragraph_format.left_indent = Cm(1.0)
                p.alignment = WD_ALIGN_PARAGRAPH.LEFT
                r = p.add_run(linea)
                r.font.size = Pt(11)
    else:
        _parrafo(doc, [
            ("TERCERO: ", True),
            "La jornada de trabajo será de ", (str(contrato.horas_semanales or 42), True),
            " horas semanales, distribuidas conforme a las necesidades de la empresa, bajo jornada ",
            (contrato.jornada or "Completa", True), ".",
        ])

    _parrafo(doc, [
        ("CUARTO: ", True),
        "El EMPLEADOR se compromete a remunerar los servicios del TRABAJADOR con un sueldo base mensual de ",
        (_clp(contrato.sueldo_bruto), True), " ",
    ])
    if tipo_contrato_codigo != "AUTOCONTRATACION":
        _parrafo(doc, [
            "Además, la Empresa pagará al trabajador una gratificación equivalente a un 25% de las remuneraciones. "
            "La gratificación indicada se pagará mensualmente en sustitución a la señalada en el Art. 47 del "
            "Código del Trabajo, según establece el Art. 50 del cuerpo legal.",
        ])
    _parrafo(doc, [
        "Las remuneraciones se pagarán, dentro de la hora siguiente del término de la jornada laboral, en "
        "moneda nacional, ",
        ("el día Cinco" if nuevo else "el día cinco hábil", nuevo),
        " del mes siguiente al que se devengaron las remuneraciones "
        "respectivas, en dinero efectivo o, por solicitarlo el trabajador en este acto, por medio de una "
        "chequera electrónica, vale vista o transferencia bancaria. Del monto de las remuneraciones, la "
        "Empresa hará las deducciones que establecen las leyes vigentes o que sean autorizadas por EL "
        "TRABAJADOR, por escrito. Todo sin perjuicio de los descuentos propios por concepto de tiempo no "
        "trabajado, debido a inasistencias, permisos y atrasos.",
    ])

    colacion = int(contrato.colacion or 0)
    movilizacion = int(contrato.movilizacion or 0)
    if colacion > 0 or movilizacion > 0:
        beneficios = []
        if colacion > 0:
            beneficios.append(f"a) Asignación de colación: {_clp(colacion)} mensuales")
        if movilizacion > 0:
            beneficios.append(f"{'b' if colacion > 0 else 'a'}) Asignación de movilización: {_clp(movilizacion)} mensuales")
        _parrafo(doc, [
            ("CUARTO BIS: ", True),
            "Adicionalmente a la remuneración pactada, el EMPLEADOR otorgará al TRABAJADOR los siguientes "
            "beneficios de carácter NO REMUNERACIONAL conforme al artículo 41 inciso 2° del Código del Trabajo: ",
            "; ".join(beneficios) + ". ",
            "Dichos montos no constituyen remuneración para efectos de cotizaciones previsionales ni de salud.",
        ])

    if tipo_contrato_codigo == "PLAZO_FIJO":
        _parrafo(doc, [
            ("QUINTO: ", True),
            "El presente contrato tiene el carácter de Plazo Fijo y durará hasta el ",
            (_fecha_larga(contrato.fecha_termino_pactada), True),
            ". Las partes pueden ponerle término, además de común acuerdo, en la forma, las condiciones y "
            "las causales que señalan los artículos 159, 160 y 161 del Código del Trabajo.",
        ])
    elif tipo_contrato_codigo == "POR_OBRA" and obra:
        _parrafo(doc, [
            ("QUINTO: ", True),
            "El presente contrato tendrá una duración determinada hasta el término de la obra ",
            (obra.nombre or "", True),
            ". Las partes pueden ponerle término, además de común acuerdo; y una de ellas, en la forma, "
            "las condiciones y las causales que señalan los artículos 159, 160 y 161 del Código del Trabajo.",
        ])
    else:
        _parrafo(doc, [
            ("QUINTO: ", True),
            "El presente contrato tiene el carácter de Indefinido. Las partes pueden ponerle término, "
            "además de común acuerdo; y una de ellas, en la forma, las condiciones y las causales que "
            "señalan los artículos 159, 160 y 161 del Código del Trabajo.",
        ])

    _parrafo(doc, [
        ("SEXTO: ", True),
        "Será obligatorio por parte del trabajador el uso de todos los elementos y equipos de protección "
        "personal que le proporcione la empresa. El no cumplimiento de esta obligación será considerado un "
        "incumplimiento grave de las obligaciones contractuales, además de exponer la vida y la salud del "
        "trabajador. La empresa se ve obligada por la normativa vigente, a sancionar al trabajador que "
        "incumpla esta obligación.",
    ])

    _parrafo(doc, [
        ("SÉPTIMO: ", True),
        "El Trabajador declara que su régimen previsional corresponde a la AFP ", (afp_nombre or "", True),
        ", mientras que para efectos de su cotización de salud se encuentra en ", (isapre_nombre or "", True), ".",
    ])

    _parrafo(doc, [
        ("OCTAVO: ", True),
        "El trabajador declara que ingresó al servicio del empleador a contar del día ",
        (_fecha_larga(contrato.fecha_inicio), True), ".",
    ])

    _parrafo(doc, [
        ("NOVENO: ", True),
        "El presente CONTRATO se firma en tres ejemplares del mismo tenor, fecha y valor probatorio, "
        "declarando EL TRABAJADOR haber recibido un ejemplar de él, y que éste es fiel reflejo de la "
        "relación laboral existente entre las partes.",
    ])

    _parrafo(doc, ["En comprobante, y previa lectura firman."], space_after=40)

    tabla = doc.add_table(rows=1, cols=2)
    tabla.autofit = True
    celda_empresa, celda_trabajador = tabla.rows[0].cells
    celda_empresa.text = f"{empresa.razon_social}\nRUT: {empresa.rut}"
    celda_trabajador.text = f"{nombre_completo}\nRUT: {empleado.rut}"
    for celda in (celda_empresa, celda_trabajador):
        for p in celda.paragraphs:
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            for r in p.runs:
                r.bold = True

    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def generar_anexo_docx(empresa, empleado, contrato, anexo, tipo_anexo_codigo, cargo_nombre,
                       obra_origen=None, obra_destino=None) -> bytes:
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21.59), Cm(27.94)
    sec.top_margin = sec.bottom_margin = sec.left_margin = sec.right_margin = Cm(2.0)
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)

    logo = _logo_bytes(getattr(empresa, "logo_url", None))
    if logo:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.add_run().add_picture(io.BytesIO(logo), height=Cm(1.6))

    _parrafo(doc, ["ANEXO DE CONTRATO"], bold_default=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=14)

    nombre_completo = f"{empleado.nombres} {empleado.apellido_paterno} {empleado.apellido_materno or ''}".strip()

    _parrafo(doc, [
        f"En {empresa.ciudad or 'Santiago'}, a ", (_fecha_larga(anexo.fecha_anexo), True),
        ", entre ", (empresa.razon_social, True), ", RUT N° ", (empresa.rut, True),
        f", domiciliado en {empresa.direccion or ''} comuna de {empresa.comuna or ''}, ciudad de {empresa.ciudad or ''}, correo electrónico ",
        (empresa.email or "", True),
        ' que en adelante se denominará "EL EMPLEADOR", y don/doña ', (nombre_completo, True),
        ", cédula nacional de identidad N° ", (empleado.rut, True),
        ", nacionalidad ", (empleado.nacionalidad or "Chilena", True),
        ", nacido el ", (_fecha_larga(empleado.fecha_nacimiento), True),
        ", de estado civil ", (empleado.estado_civil or "", True),
        ", domiciliado en ", (empleado.direccion or "", True), ", comuna de ", (empleado.comuna or "", True),
        ", región ", (empleado.region or "", True),
        ", correo electrónico ", (empleado.email_personal or empleado.email_corporativo or "", True),
        ' en adelante "EL TRABAJADOR" se ha convenido el siguiente contrato de trabajo, en adelante el "ANEXO DE CONTRATO":',
    ])

    _parrafo(doc, ["COMPARECENCIA:"], bold_default=True, space_after=6)
    _parrafo(doc, [
        "Con Fecha ", (_fecha_larga(contrato.fecha_contrato), True),
        " Las partes declaran que han suscrito un contrato de trabajo en virtud del cual don/doña ",
        (nombre_completo, True), ", ha prestado servicios en calidad de ", (cargo_nombre or "", True),
        ', para la empresa, en adelante el "Contrato de trabajo" y que se encuentra plenamente vigente.',
    ])
    _parrafo(doc, [
        "Además, Las partes acuerdan de esta fecha que se modificará la cláusula Segunda del contrato original en lo siguiente.",
    ])

    _parrafo(doc, ["CLÁUSULAS:"], bold_default=True, space_after=6)

    def _lugar(obra):
        return [
            ("“", False), (obra.nombre or "", True), " ubicado en ", (obra.direccion or "", True),
            ", Comuna de ", (obra.comuna or "", True), ", Región ", (obra.region or "", True), ("”", False),
        ]

    if tipo_anexo_codigo == "TRASLADO" and obra_destino:
        _parrafo(doc, [("PRIMERO: ", True), ("Modificación de Lugar de Trabajo:", True)])
        origen = _lugar(obra_origen) if obra_origen else [("la obra indicada en el contrato original", False)]
        _parrafo(doc, [
            "A partir de la fecha indicada en el presente anexo, los servicios que se prestaban en el establecimiento ",
            *origen,
            " dejarán de prestarse en dicho lugar. El trabajador se traslada al siguiente cargo y establecimiento, ", (cargo_nombre or "", True),
            ", prestando sus servicios en ", *_lugar(obra_destino),
            ", sin perjuicio de la facultad del empleador de alterar, por causa justificada, el sitio o recinto en que "
            "han de prestarse los servicios, con la sola limitación de que se trate de labores similares y que el nuevo "
            "sitio o recinto quede dentro de la misma localidad o ciudad, sin que ello importe menoscabo para el "
            "trabajador, conforme al artículo 12 del Código del Trabajo.",
        ])
    elif tipo_anexo_codigo == "PRORROGA_PLAZO":
        fecha_anterior = (anexo.valor_anterior or {}).get("fecha_termino_pactada")
        fecha_nueva = (anexo.valor_nuevo or {}).get("fecha_termino_pactada")
        fecha_anterior_dt = date.fromisoformat(fecha_anterior) if fecha_anterior else None
        fecha_nueva_dt = date.fromisoformat(fecha_nueva) if fecha_nueva else None
        if fecha_anterior_dt is None and anexo.fecha_anexo:
            from datetime import timedelta
            fecha_anterior_dt = anexo.fecha_anexo - timedelta(days=1)
        if fecha_nueva_dt is None:
            fecha_nueva_dt = contrato.fecha_termino_pactada
        _parrafo(doc, [("PRIMERO: Modificación de duración Contrato: ", True)])
        _parrafo(doc, [
            'Cláusula que establece: "Las partes acuerdan prorrogar el contrato de trabajo que vence el ',
            (_fecha_larga(fecha_anterior_dt), True),
            ', hasta el ', (_fecha_larga(fecha_nueva_dt), True), '.',
        ])
    elif tipo_anexo_codigo == "CONV_INDEFINIDO":
        _parrafo(doc, [("PRIMERO: Modificación de duración Contrato: ", True)])
        _parrafo(doc, [
            'Cláusula que establece: "Las partes vienen a acordar que el contrato de trabajo suscrito con fecha ',
            (_fecha_larga(contrato.fecha_contrato), True),
            ", originalmente pactado a plazo fijo, se modifica en cuanto a su duración, pasando a tener el "
            "carácter de contrato de trabajo de duración indefinida a contar de la fecha de suscripción del "
            "presente Anexo. En todo lo no modificado por el presente instrumento, se mantienen plenamente "
            "vigentes las demás cláusulas y condiciones del contrato original.",
        ])
    elif tipo_anexo_codigo == "MOD_REMUNER":
        _parrafo(doc, [("PRIMERO: Modificación de Remuneración: ", True)])
        _parrafo(doc, [
            'Cláusula que establece: "Las partes acuerdan modificar la remuneración pactada, '
            'la que a contar de esta fecha será de ', (_clp(anexo.nuevo_sueldo), True),
            ' bruto mensual."',
        ])
        if anexo.observacion:
            _parrafo(doc, [("SEGUNDO: Observaciones: ", True), (anexo.observacion, True)])
    elif tipo_anexo_codigo == "MOD_CARGO":
        _parrafo(doc, [("PRIMERO: Modificación de Cargo: ", True)])
        _parrafo(doc, [
            'Cláusula que establece: "Las partes acuerdan modificar el cargo desempeñado por EL TRABAJADOR, '
            'quien a contar de esta fecha se desempeñará como ', (anexo.nuevo_cargo or "", True), '."',
        ])
        if anexo.observacion:
            _parrafo(doc, [("SEGUNDO: Observaciones: ", True), (anexo.observacion, True)])
    elif tipo_anexo_codigo == "AUTORIZ_ALZA_HOMBRE":
        equipo = anexo.observacion or "Alza Hombre"
        _parrafo(doc, [("PRIMERO: Autorización para Operar Equipo Alza Hombre: ", True)])
        _parrafo(doc, [
            'Cláusula que establece: "Las partes dejan constancia de que EL TRABAJADOR cuenta con Certificado '
            'Psicosensotécnico vigente que acredita su aptitud psicofísica para la labor, en virtud de lo cual '
            'EL EMPLEADOR autoriza a EL TRABAJADOR a operar el equipo ', (equipo, True),
            ', correspondiente a una plataforma elevadora de personal (Alza Hombre), debiendo dar estricto '
            'cumplimiento a las normas de seguridad establecidas en el Procedimiento de Trabajo Seguro para '
            'Trabajo en Altura de la empresa, la Ley N°16.744 sobre Accidentes del Trabajo y Enfermedades '
            'Profesionales, el D.S. N°594 del Ministerio de Salud y el D.S. N°44 del Ministerio del Trabajo '
            'sobre gestión de riesgos laborales. EL TRABAJADOR se obliga a mantener vigente dicho certificado '
            'mientras opere el equipo señalado, debiendo informar a EL EMPLEADOR con la antelación suficiente '
            'para gestionar su renovación, quedando prohibida la operación del equipo con el certificado vencido."',
        ])
    else:
        _parrafo(doc, [("PRIMERO: ", True), (anexo.observacion or "", True)])

    _parrafo(doc, [("SEGUNDO: Final", True)])
    _parrafo(doc, ["En todo lo no modificado por el presente instrumento, seguirá rigiendo el Contrato de Trabajo."])
    _parrafo(doc, ["El presente instrumento se firma en dos ejemplares del mismo tenor, quedando uno en poder de cada parte."], space_after=40)

    tabla = doc.add_table(rows=1, cols=2)
    tabla.autofit = True
    celda_empresa, celda_trabajador = tabla.rows[0].cells
    celda_empresa.text = f"{empresa.razon_social}\nRUT: {empresa.rut}"
    celda_trabajador.text = f"{nombre_completo}\nRUT: {empleado.rut}"
    for celda in (celda_empresa, celda_trabajador):
        for p in celda.paragraphs:
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            for r in p.runs:
                r.bold = True

    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


# ─── ENTREGA DE REGLAMENTO INTERNO ───────────────────────────────────────────

MESES_RRHH = ["enero","febrero","marzo","abril","mayo","junio",
               "julio","agosto","septiembre","octubre","noviembre","diciembre"]


def generar_reglamento_docx(empresa, empleado, fecha_entrega: date, cargo_nombre: str = "") -> bytes:
    doc = Document()
    section = doc.sections[0]
    section.page_width    = Cm(21.59)
    section.page_height   = Cm(27.94)
    section.left_margin   = Cm(2.5)
    section.right_margin  = Cm(2.5)
    section.top_margin    = Cm(2.0)
    section.bottom_margin = Cm(2.0)
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)

    nombre_empleado = f"{empleado.nombres} {empleado.apellido_paterno} {empleado.apellido_materno or ''}".strip()
    empresa_nombre  = empresa.razon_social or ""

    # Logo
    logo = _logo_bytes(getattr(empresa, "logo_url", None))
    if logo:
        p_logo = doc.add_paragraph()
        p_logo.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_logo.add_run().add_picture(io.BytesIO(logo), height=Cm(1.6))

    # Título
    p_titulo = doc.add_paragraph()
    p_titulo.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_titulo.paragraph_format.space_after = Pt(16)
    r = p_titulo.add_run(
        "FORMULARIO RECEPCIÓN DEL REGLAMENTO INTERNO DE ORDEN, HIGIENE Y SEGURIDAD, "
        "ART. 67º DE LA LEY Nº 16.744, TITULO III DEL CÓDIGO DEL TRABAJO, D.F.L. N° 1"
    )
    r.bold = True
    r.font.size = Pt(11)

    # Párrafos
    for txt in [
        f"Declaro haber recibido en forma gratuita, enviada por la empresa a través de correo electrónico, una copia "
        f"del reglamento interno de orden, higiene y seguridad de la empresa {empresa_nombre} de acuerdo a lo "
        f"establecido en el Art. 56 del D.S. N° 44 y Art. 67 de la Ley 16.744.",
        "Asumo mi responsabilidad de dar lectura a su contenido y dar cumplimiento a las obligaciones, prohibiciones, "
        "normas de orden, higiene y seguridad que en él están escritas, como así también a las disposiciones "
        "establecidas por el Organismo Administrador del Seguro de Accidentes del Trabajo y Enfermedades "
        "Profesionales a que se encuentre adherida la empresa.",
    ]:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        p.paragraph_format.space_after = Pt(10)
        r = p.add_run(txt)
        r.font.size = Pt(10)

    doc.add_paragraph("- " * 55).runs[0].font.size = Pt(8)

    # Tabla datos
    fecha_str = f"{fecha_entrega.day:02d} {MESES_RRHH[fecha_entrega.month-1]} {fecha_entrega.year}" if fecha_entrega else ""
    email_empleado = getattr(empleado, "email_corporativo", None) or getattr(empleado, "email_personal", None) or ""
    tbl = doc.add_table(rows=6, cols=2)
    tbl.style = "Table Grid"
    for i, (lbl, val) in enumerate([
        ("Nombre completo",       nombre_empleado),
        ("R.U.T.",                empleado.rut or ""),
        ("Correo electrónico",   email_empleado),
        ("Cargo",                 cargo_nombre),
        ("Firma del trabajador",  ""),
        ("Fecha de entrega",      fecha_str),
    ]):
        tbl.rows[i].cells[0].text = lbl
        tbl.rows[i].cells[1].text = val
        tbl.rows[i].cells[0].paragraphs[0].runs[0].bold = True if tbl.rows[i].cells[0].paragraphs[0].runs else False
        tbl.rows[i].cells[0].width = Cm(5.5)
        tbl.rows[i].cells[1].width = Cm(11.5)
        if lbl == "Firma del trabajador":
            tbl.rows[i].height = Cm(2.5)

    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


# ─── ENTREGA DE EPP ───────────────────────────────────────────────────────────

def _set_cell_bg_epp(cell, hex_color: str):
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement
    tc = cell._tc
    tcPr = tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_color)
    tcPr.append(shd)


def _cell_text(cell, text="", bold=False, size=9, align=WD_ALIGN_PARAGRAPH.LEFT):
    cell.text = ""
    p = cell.paragraphs[0]
    p.alignment = align
    p.paragraph_format.space_before = Pt(1)
    p.paragraph_format.space_after = Pt(1)
    if text:
        r = p.add_run(str(text))
        r.bold = bold
        r.font.size = Pt(size)


def generar_epp_docx(empresa, empleado, entrega, cargo_nombre: str = "") -> bytes:
    from docx.enum.table import WD_ALIGN_VERTICAL
    doc = Document()
    section = doc.sections[0]
    section.page_width    = Cm(21.59)
    section.page_height   = Cm(27.94)
    section.left_margin   = Cm(1.8)
    section.right_margin  = Cm(1.8)
    section.top_margin    = Cm(1.5)
    section.bottom_margin = Cm(1.5)
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(9)

    nombre_empleado = f"{empleado.nombres} {empleado.apellido_paterno} {empleado.apellido_materno or ''}".strip()
    fecha_entrega   = entrega.fecha_entrega
    entregado_por   = entrega.entregado_por or ""
    items           = entrega.items or []

    # ── Encabezado: logo + título + folio ─────────────────────────────────────
    hdr = doc.add_table(rows=1, cols=3)
    hdr.style = "Table Grid"

    logo_cell = hdr.rows[0].cells[0]
    logo_cell.width = Cm(3.5)
    logo_cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    logo_cell.text = ""
    p_logo = logo_cell.paragraphs[0]
    p_logo.alignment = WD_ALIGN_PARAGRAPH.CENTER
    logo = _logo_bytes(getattr(empresa, "logo_url", None))
    if logo:
        p_logo.add_run().add_picture(io.BytesIO(logo), height=Cm(1.6))
    else:
        r = p_logo.add_run(getattr(empresa, "razon_social", "") or "")
        r.bold = True
        r.font.size = Pt(10)

    title_cell = hdr.rows[0].cells[1]
    title_cell.width = Cm(13.0)
    title_cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    _cell_text(title_cell, "REGISTRO DE ENTREGA DE ELEMENTOS DE PROTECCIÓN PERSONAL",
               bold=True, size=11, align=WD_ALIGN_PARAGRAPH.CENTER)

    folio_cell = hdr.rows[0].cells[2]
    folio_cell.width = Cm(3.0)
    _cell_text(folio_cell, f"Folio N°\n{entrega.folio or ''}", size=8, align=WD_ALIGN_PARAGRAPH.CENTER)

    doc.add_paragraph()

    # ── Texto legal ───────────────────────────────────────────────────────────
    p_ley = doc.add_paragraph()
    p_ley.paragraph_format.space_after = Pt(8)
    r1 = p_ley.add_run('De acuerdo a lo estipulado en la ')
    r1.font.size = Pt(9)
    r2 = p_ley.add_run('Ley 16.744 Art. 68 inciso tres')
    r2.bold = True; r2.font.size = Pt(9)
    r3 = p_ley.add_run(
        ' "Las empresas deberán proporcionar a sus trabajadores los equipos e implementos de '
        'protección necesarios no pudiendo en caso alguno cobrarles su valor".'
    )
    r3.font.size = Pt(9); r3.italic = True

    # ── Datos del trabajador ──────────────────────────────────────────────────
    datos = doc.add_table(rows=4, cols=2)
    datos.style = "Table Grid"
    filas_datos = [
        ("Nombre del trabajador", nombre_empleado),
        ("Cédula de Identidad",   empleado.rut or ""),
        ("Cargo",                 cargo_nombre or ""),
        ("Área / Obra / Faena",   empresa.razon_social or ""),
    ]
    for i, (lbl, val) in enumerate(filas_datos):
        _cell_text(datos.rows[i].cells[0], lbl, bold=True, size=9)
        _cell_text(datos.rows[i].cells[1], val, size=9)
        datos.rows[i].cells[0].width = Cm(5.0)
        datos.rows[i].cells[1].width = Cm(14.5)

    doc.add_paragraph()

    # ── Subtítulo ─────────────────────────────────────────────────────────────
    p_sub = doc.add_paragraph("REGISTRO PERSONAL DE ENTREGA DE EPP")
    p_sub.runs[0].bold = True
    p_sub.runs[0].font.size = Pt(10)
    p_sub.paragraph_format.space_after = Pt(4)

    # ── Tabla EPP — 6 columnas ────────────────────────────────────────────────
    n_rows = max(len(items), 8)
    epp_tbl = doc.add_table(rows=n_rows + 1, cols=6)
    epp_tbl.style = "Table Grid"

    headers    = ["Elemento entregado", "Cantidad", "Fecha de Entrega", "Entregado por", "Recibí conforme", "Observación"]
    col_widths = [Cm(5.5), Cm(2.0), Cm(3.0), Cm(3.0), Cm(3.0), Cm(3.0)]
    for i, h in enumerate(headers):
        _cell_text(epp_tbl.rows[0].cells[i], h, bold=True, size=8, align=WD_ALIGN_PARAGRAPH.CENTER)
        _set_cell_bg_epp(epp_tbl.rows[0].cells[i], "D9EAD3")

    fecha_str = f"{fecha_entrega.day:02d}-{fecha_entrega.month:02d}-{fecha_entrega.year}" if fecha_entrega else ""
    for idx in range(n_rows):
        row = epp_tbl.rows[idx + 1]
        row.height = Cm(0.7)
        if idx < len(items):
            item = items[idx]
            _cell_text(row.cells[0], item.get("elemento", item.get("item", "")), size=8)
            _cell_text(row.cells[1], str(item.get("cantidad", 1)), size=8, align=WD_ALIGN_PARAGRAPH.CENTER)
            _cell_text(row.cells[2], fecha_str, size=8, align=WD_ALIGN_PARAGRAPH.CENTER)
            _cell_text(row.cells[3], entregado_por, size=8, align=WD_ALIGN_PARAGRAPH.CENTER)

    for row in epp_tbl.rows:
        for i, w in enumerate(col_widths):
            row.cells[i].width = w

    doc.add_paragraph()

    # ── Declaraciones ─────────────────────────────────────────────────────────
    for txt in [
        "El trabajador se compromete a mantener los Elementos de Protección Personal en buen estado, "
        "declara haberlos recibido en forma gratuita y usarlos correctamente cada vez que una actividad lo requiera.",
        "El trabajador declara que al momento de recibir sus elementos de protección personal ha recibido la "
        "capacitación necesaria para el correcto uso y cuidado de estos.",
    ]:
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(6)
        r = p.add_run(txt)
        r.font.size = Pt(8); r.italic = True

    # ── Firmas ────────────────────────────────────────────────────────────────
    firma = doc.add_table(rows=2, cols=2)
    _set_table_light_borders(firma)
    _cell_text(firma.rows[0].cells[0], "Entregado por", bold=True, size=9, align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(firma.rows[0].cells[1], "Firma Trabajador / Recibí conforme", bold=True, size=9, align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(firma.rows[1].cells[0], entregado_por, size=9, align=WD_ALIGN_PARAGRAPH.CENTER)
    for row in firma.rows:
        row.cells[0].width = Cm(9.75)
        row.cells[1].width = Cm(9.75)
        row.height = Cm(2.0)

    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def generar_pacto_horas_extra_docx(empresa, empleado, contrato, pacto, cargo_nombre: str = "") -> bytes:
    from decimal import Decimal
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)

    # Logo
    logo = _logo_bytes(getattr(empresa, "logo_url", None))
    if logo:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.add_run().add_picture(io.BytesIO(logo), height=Cm(1.6))

    _parrafo(doc, ["PACTO DE HORAS EXTRAORDINARIAS"], bold_default=True,
             align=WD_ALIGN_PARAGRAPH.CENTER, space_after=6)
    _parrafo(doc, ["(Artículos 30, 31 y 32 del Código del Trabajo)"], bold_default=False,
             align=WD_ALIGN_PARAGRAPH.CENTER, space_after=16)

    nombre_completo = f"{empleado.nombres} {empleado.apellido_paterno} {empleado.apellido_materno or ''}".strip()
    recargo_pct = max(50, int(Decimal(str(pacto.porcentaje_recargo)) * 100))
    # Art. 31 CT: máximo legal de 2 horas extraordinarias por día.
    tope = min(int(pacto.tope_horas_diarias or 2), 2)

    _parrafo(doc, [
        f"En {empresa.ciudad or 'Santiago'}, a ", (_fecha_larga(pacto.fecha_inicio), True),
        ", entre ", (empresa.razon_social or "", True),
        ", RUT N° ", (empresa.rut or "", True),
        ", representado por ", (empresa.representante_legal or "", True),
        ', en adelante "EL EMPLEADOR", y don/doña ',
        (nombre_completo, True), ", RUT ", (empleado.rut or "", True),
        f', que se desempeña como {cargo_nombre or "trabajador/a"}, en adelante "EL TRABAJADOR", se conviene el siguiente Pacto de Horas Extraordinarias:',
    ])

    _parrafo(doc, [
        ("PRIMERO: ", True),
        "Conforme al artículo 30 del Código del Trabajo, se entiende por jornada extraordinaria la que excede del máximo legal "
        "o de la pactada contractualmente, si fuese menor. De acuerdo con el artículo 31 del Código del Trabajo, y atendido que "
        "las faenas que desarrolla EL TRABAJADOR, por su naturaleza, no perjudican su salud, las partes acuerdan que podrá laborar "
        "horas extraordinarias hasta un máximo de ",
        (f"{tope}", True), " horas por día, adicionales a la jornada ordinaria pactada.",
    ])

    _parrafo(doc, [
        ("SEGUNDO: ", True),
        "Las horas extraordinarias se pagarán con un recargo del ",
        (f"{recargo_pct}%", True),
        " sobre el sueldo convenido para la jornada ordinaria, conforme a los artículos 31 y 32 del Código del Trabajo, "
        "y se liquidarán y pagarán conjuntamente con las remuneraciones ordinarias del respectivo período.",
    ])

    _parrafo(doc, [
        ("TERCERO: ", True),
        "Según el artículo 32 del Código del Trabajo, el presente pacto se celebra por escrito para atender necesidades o "
        "situaciones temporales de la empresa, y tendrá una vigencia transitoria desde el ",
        (_fecha_larga(pacto.fecha_inicio), True), " hasta el ",
        (_fecha_larga(pacto.fecha_termino), True),
        ", no superior a tres meses, pudiendo renovarse por acuerdo escrito de las partes.",
    ])

    _parrafo(doc, [
        ("CUARTO: ", True),
        "Sin perjuicio de lo anterior, se considerarán extraordinarias las horas que se trabajen en exceso de la jornada pactada "
        "con conocimiento de EL EMPLEADOR, de conformidad con el inciso segundo del artículo 32 del Código del Trabajo.",
    ])

    _parrafo(doc, [
        ("QUINTO: ", True),
        "Las partes podrán acordar por escrito que las horas extraordinarias se compensen por días adicionales de feriado, "
        "en los términos y con los límites del artículo 32 del Código del Trabajo, modificado por la Ley N° 21.561.",
    ])

    _parrafo(doc, [("SEXTO: Normas legales aplicables. ", True),
                   "Las partes declaran conocer el texto de los artículos 31 y 32 del Código del Trabajo, que se transcriben:"])
    _parrafo(doc, [("Artículo 31: ", True),
        '"En las faenas que, por su naturaleza, no perjudiquen la salud del trabajador, podrán pactarse horas '
        'extraordinarias hasta un máximo de dos por día, las que se pagarán con el recargo señalado en el artículo siguiente."'])
    _parrafo(doc, [("Artículo 32: ", True),
        '"Las horas extraordinarias sólo podrán pactarse para atender necesidades o situaciones temporales de la empresa. '
        'Dichos pactos deberán constar por escrito y tener una vigencia transitoria no superior a tres meses, pudiendo '
        'renovarse por acuerdo de las partes. No obstante la falta de pacto escrito, se considerarán extraordinarias las que '
        'se trabajen en exceso de la jornada pactada, con conocimiento del empleador. Las horas extraordinarias se pagarán '
        'con un recargo del cincuenta por ciento sobre el sueldo convenido para la jornada ordinaria y deberán liquidarse y '
        'pagarse conjuntamente con las remuneraciones ordinarias del respectivo período. En caso de que no exista sueldo '
        'convenido, o éste sea inferior al ingreso mínimo mensual que determina la ley, éste constituirá la base de cálculo '
        'para el respectivo recargo."'])
    _parrafo(doc, ["Conforme a la Ley N° 21.561, el artículo 32 permite además que las partes acuerden por escrito compensar "
                   "las horas extraordinarias con días adicionales de feriado, con un máximo de cinco días hábiles al año."])

    _parrafo(doc, ["En señal de conformidad, las partes firman el presente pacto en dos ejemplares de igual valor y fecha."],
             space_after=40)

    # Firmas
    firma = doc.add_table(rows=2, cols=2)
    _set_table_light_borders(firma)
    _cell_text(firma.rows[0].cells[0], "\n\n\n____________________________\nFirma Empleador",
               size=10, align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(firma.rows[0].cells[1], "\n\n\n____________________________\nFirma Trabajador",
               size=10, align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(firma.rows[1].cells[0], empresa.razon_social or "", bold=True, size=9, align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(firma.rows[1].cells[1], nombre_completo, size=9, align=WD_ALIGN_PARAGRAPH.CENTER)
    for row in firma.rows:
        row.cells[0].width = Cm(9.75)
        row.cells[1].width = Cm(9.75)
        row.height = Cm(2.0)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ── Causales legales de despido ──────────────────────────────────────────────
CAUSALES_DESPIDO = {
    # Art. 159 – Término sin responsabilidad del empleador
    "159_1": ("Art. 159 N°1", "Mutuo acuerdo de las partes", False, False),
    "159_2": ("Art. 159 N°2", "Renuncia del trabajador", False, False),
    "159_4": ("Art. 159 N°4", "Vencimiento del plazo convenido en el contrato", False, False),
    "159_5": ("Art. 159 N°5", "Conclusión del trabajo o servicio que dio origen al contrato", False, False),
    "159_6": ("Art. 159 N°6", "Caso fortuito o fuerza mayor", False, False),
    # Art. 160 – Despido disciplinario (sin indemnización)
    "160_1": ("Art. 160 N°1", "Falta de probidad del trabajador en el desempeño de sus funciones", False, False),
    "160_1b": ("Art. 160 N°1 letra b)", "Conductas de acoso sexual", False, False),
    "160_1f": ("Art. 160 N°1 letra f)", "Conductas de acoso laboral", False, False),
    "160_3": ("Art. 160 N°3", "No concurrencia del trabajador a sus labores sin causa justificada durante dos días seguidos, dos lunes en el mes o un total de tres días en el mes", False, False),
    "160_4": ("Art. 160 N°4", "Abandono del trabajo por parte del trabajador", False, False),
    "160_5": ("Art. 160 N°5", "Actos, omisiones o imprudencias temerarias que afecten a la seguridad o al funcionamiento del establecimiento, a la seguridad o a la actividad de los trabajadores, o a la salud de éstos", False, False),
    "160_7": ("Art. 160 N°7", "Incumplimiento grave de las obligaciones que impone el contrato de trabajo", False, False),
    # Art. 161 – Necesidades de la empresa (con indemnización)
    "161_1": ("Art. 161 inciso 1°", "Necesidades de la empresa, establecimiento o servicio, tales como las derivadas de la racionalización o modernización de los mismos, bajas en la productividad, cambios en las condiciones del mercado o de la economía, que hagan necesaria la separación de uno o más trabajadores", True, True),
    "161_2": ("Art. 161 inciso 2°", "Desahucio del empleador (trabajadores con poder de representación o de dirección, o trabajadores de casa particular)", True, True),
}

MOTIVOS_AMONESTACION = [
    "Atrasos reiterados e injustificados al lugar de trabajo",
    "Ausencia injustificada al trabajo",
    "Incumplimiento del Reglamento Interno de Orden, Higiene y Seguridad",
    "Trato irrespetuoso hacia compañeros de trabajo o jefaturas",
    "Negligencia o descuido en el desempeño de sus funciones",
    "No uso de Elementos de Protección Personal (EPP) obligatorios",
    "Uso indebido de herramientas, equipos o bienes de la empresa",
    "Incumplimiento de instrucciones impartidas por el empleador",
    "Conducta inapropiada en el lugar de trabajo",
    "Daño a bienes de la empresa por dolo o negligencia",
    "Otro motivo",
]


def generar_amonestacion_docx(empresa, empleado, motivo: str, descripcion: str, fecha: date, cargo_nombre: str = "") -> bytes:
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)

    logo = _logo_bytes(getattr(empresa, "logo_url", None))
    if logo:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.add_run().add_picture(io.BytesIO(logo), height=Cm(1.6))

    _parrafo(doc, ["CARTA DE AMONESTACIÓN"], bold_default=True,
             align=WD_ALIGN_PARAGRAPH.CENTER, space_after=6)
    _parrafo(doc, [f"{empresa.ciudad or 'Santiago'}, {_fecha_larga(fecha)}"],
             align=WD_ALIGN_PARAGRAPH.RIGHT, space_after=16)

    nombre_completo = f"{empleado.nombres} {empleado.apellido_paterno} {empleado.apellido_materno or ''}".strip()

    _parrafo(doc, [
        "Señor(a)\n", (nombre_completo, True), "\n",
        f"Cargo: {cargo_nombre or 'Trabajador/a'}\n",
        f"RUT: {empleado.rut or ''}\n",
        "Presente",
    ], space_after=16, align=WD_ALIGN_PARAGRAPH.LEFT)

    _parrafo(doc, ["Estimado/a señor(a) ", (nombre_completo, True), ":"], space_after=10, align=WD_ALIGN_PARAGRAPH.LEFT)

    _parrafo(doc, [
        "Por medio de la presente, ", (empresa.razon_social or "", True),
        f", RUT {empresa.rut or ''}, se dirige a usted con el objeto de comunicarle formalmente ",
        ("una amonestación escrita", True),
        f", en razón de los siguientes hechos:",
    ])

    _parrafo(doc, [motivo.upper()], bold_default=True, space_after=6)
    if descripcion:
        _parrafo(doc, [descripcion], space_after=14)

    _parrafo(doc, [
        "Lo anterior constituye un incumplimiento a las obligaciones que le impone el contrato de trabajo y el Reglamento Interno de Orden, Higiene y Seguridad, "
        "y podría ser constitutivo de causal de término de contrato conforme al artículo 160 N°7 del Código del Trabajo en caso de reincidencia."
    ])

    _parrafo(doc, [
        "Le solicitamos enmiende su conducta para evitar medidas más graves. La presente carta será archivada en su carpeta de personal.",
    ], space_after=40)

    # Firmas
    firma = doc.add_table(rows=2, cols=2)
    _set_table_light_borders(firma)
    _cell_text(firma.rows[0].cells[0], "\n\n\n____________________________\nFirma Empleador",
               size=10, align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(firma.rows[0].cells[1], "\n\n\n____________________________\nFirma Trabajador / Notificado",
               size=10, align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(firma.rows[1].cells[0], empresa.razon_social or "", bold=True, size=9, align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(firma.rows[1].cells[1], nombre_completo, size=9, align=WD_ALIGN_PARAGRAPH.CENTER)
    for row in firma.rows:
        row.cells[0].width = Cm(9.75)
        row.cells[1].width = Cm(9.75)
        row.height = Cm(2.0)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def generar_carta_despido_docx(
    empresa, empleado, contrato,
    causal_codigo: str,
    fecha_termino: date,
    fecha_emision: date = None,
    cargo_nombre: str = "",
    dias_trabajados_mes: int = 0,
    monto_dias_trabajados: int = 0,
    vacaciones_proporcionales: int = 0,
    indemnizacion_anos: int = 0,
    aviso_previo: int = 0,
    indem_tiempo_servido: int = 0,
    anos_servicio: int = 0,
    gratificacion: int = 0,
    rem_pendiente: int = 0,
    descripcion_adicional: str = "",
    desc_afp: int = 0,
    desc_salud: int = 0,
    desc_afc: int = 0,
    tasa_afp: float = 0.1144,
    dias_ganados_vac: float = 0,
    dias_tomados_vac: float = 0,
    dias_pendientes_vac: float = 0,
    dias_calendario_vac: float = 0,
    dias_inhabiles_vac: float = 0,
    anticipo: int = 0,
) -> bytes:
    from decimal import Decimal
    causal_info = CAUSALES_DESPIDO.get(causal_codigo, ("", causal_codigo, False, False))
    art_ref, causal_texto, tiene_indem, tiene_aviso = causal_info
    fecha_emision = fecha_emision or fecha_termino

    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)

    logo = _logo_bytes(getattr(empresa, "logo_url", None))
    if logo:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.add_run().add_picture(io.BytesIO(logo), height=Cm(1.6))

    _parrafo(doc, ["CARTA DE AVISO DE TÉRMINO DE CONTRATO DE TRABAJO"], bold_default=True,
             align=WD_ALIGN_PARAGRAPH.CENTER, space_after=6)
    _parrafo(doc, [f"{empresa.ciudad or 'Santiago'}, {_fecha_larga(fecha_emision)}"],
             align=WD_ALIGN_PARAGRAPH.RIGHT, space_after=16)

    nombre_completo = f"{empleado.nombres} {empleado.apellido_paterno} {empleado.apellido_materno or ''}".strip()

    _parrafo(doc, [
        "Señor(a)\n", (nombre_completo, True), "\n",
        f"Cargo: {cargo_nombre or 'Trabajador/a'}\n",
        f"RUT: {empleado.rut or ''}\n",
        "Presente",
    ], space_after=16, align=WD_ALIGN_PARAGRAPH.LEFT)

    _parrafo(doc, ["Estimado/a señor(a) ", (nombre_completo, True), ":"], space_after=10, align=WD_ALIGN_PARAGRAPH.LEFT)

    _parrafo(doc, [
        f"Por medio de la presente, {empresa.razon_social or ''}, RUT {empresa.rut or ''}, ",
        "comunica a usted el término de su contrato de trabajo a contar del día ",
        (_fecha_larga(fecha_termino), True),
        f", invocando la causal contemplada en el ", (art_ref, True),
        " del Código del Trabajo, esto es: ",
    ])

    descripcion_adicional = _normalizar_espacios(descripcion_adicional)
    causal_run = f'"{causal_texto}."' + (f" {descripcion_adicional}" if descripcion_adicional else "")
    _parrafo(doc, [causal_run], bold_default=True, space_after=10)

    if contrato.fecha_inicio:
        _parrafo(doc, [
            f"El trabajador ingresó a prestar servicios el día ",
            (_fecha_larga(contrato.fecha_inicio), True),
            f", acumulando {anos_servicio} año(s) de servicios.",
        ], space_after=10)

    # monto_dias_trabajados ya incluye gratificación proporcional (combinados en frontend)
    total_descuentos = desc_afp + desc_salud + desc_afc
    neto_dias = monto_dias_trabajados - total_descuentos
    total = neto_dias + rem_pendiente + vacaciones_proporcionales + indemnizacion_anos + aviso_previo + indem_tiempo_servido - anticipo

    label_dias = f"Remuneración días trabajados — {dias_trabajados_mes} días"
    if gratificacion > 0:
        label_dias += " (incl. gratif. prop.)"

    items = []
    if monto_dias_trabajados > 0:
        items += [
            (label_dias, monto_dias_trabajados),
            (f"  − AFP ({tasa_afp*100:.2f}%)", -desc_afp),
            ("  − Salud (7.00%)", -desc_salud),
            ("  − AFC (0.60%)", -desc_afc),
            ("  Neto días trabajados", neto_dias),
        ]
    if rem_pendiente > 0:
        items.append((f"Colación y movilización proporcional — {dias_trabajados_mes} días (no imponible)", rem_pendiente))
    if anticipo > 0:
        items.append(("Anticipo", -anticipo))
        items.append(("Total adeudado mes", neto_dias + rem_pendiente - anticipo))
    if vacaciones_proporcionales > 0:
        if dias_ganados_vac:
            label_vac = f"Vacaciones proporcionales (Art. 67 CT) — {dias_ganados_vac} días"
        else:
            label_vac = "Vacaciones proporcionales (Art. 67 CT)"
        items.append((label_vac, vacaciones_proporcionales))
    if tiene_indem and indemnizacion_anos > 0:
        items.append((f"Indemnización por años de servicio (Art. 163 CT) — {anos_servicio} año(s)", indemnizacion_anos))
    if tiene_aviso and aviso_previo > 0:
        items.append(("Indemnización sustitutiva de aviso previo (Art. 161 CT)", aviso_previo))
    if indem_tiempo_servido > 0:
        items.append(("Indemnización por tiempo servido (Art. 163 bis CT) — 2,5 días/mes", indem_tiempo_servido))

    _parrafo(doc, ["En virtud de lo anterior, se pone a su disposición el siguiente finiquito:"], space_after=8)

    tbl = doc.add_table(rows=len(items) + 2, cols=2)
    _set_table_light_borders(tbl)
    # Header
    _cell_text(tbl.rows[0].cells[0], "CONCEPTO", bold=True, size=10, align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(tbl.rows[0].cells[1], "MONTO ($)", bold=True, size=10, align=WD_ALIGN_PARAGRAPH.CENTER)
    for i, (concepto, monto) in enumerate(items, 1):
        sub = concepto == "Total adeudado mes"
        _cell_text(tbl.rows[i].cells[0], concepto, bold=sub, size=10)
        _cell_text(tbl.rows[i].cells[1], f"${monto:,}".replace(",", "."), bold=sub, size=10, align=WD_ALIGN_PARAGRAPH.RIGHT)
    # Total
    total_row = tbl.rows[len(items) + 1]
    _cell_text(total_row.cells[0], "TOTAL FINIQUITO", bold=True, size=11, align=WD_ALIGN_PARAGRAPH.RIGHT)
    _cell_text(total_row.cells[1], f"${total:,}".replace(",", "."), bold=True, size=11, align=WD_ALIGN_PARAGRAPH.RIGHT)
    tbl.columns[0].width = Cm(12.5)
    tbl.columns[1].width = Cm(5.0)

    doc.add_paragraph()
    _parrafo(doc, [
        "El trabajador tiene derecho a reclamar ante la Inspección del Trabajo o los Tribunales de Justicia "
        "dentro del plazo de 60 días hábiles desde la separación (Art. 168 CT). El finiquito tendrá poder "
        "liberatorio cuando sea ratificado ante ministro de fe (Notario, Inspector del Trabajo o presidente "
        "de la organización sindical, Art. 177 CT).",
    ], space_after=40)

    # Firmas
    firma = doc.add_table(rows=2, cols=2)
    _set_table_light_borders(firma)
    _cell_text(firma.rows[0].cells[0], "\n\n\n____________________________\nFirma Empleador",
               size=10, align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(firma.rows[0].cells[1], "\n\n\n____________________________\nFirma Trabajador / Recibí conforme",
               size=10, align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(firma.rows[1].cells[0], empresa.razon_social or "", bold=True, size=9, align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(firma.rows[1].cells[1], nombre_completo, size=9, align=WD_ALIGN_PARAGRAPH.CENTER)
    for row in firma.rows:
        row.cells[0].width = Cm(9.75)
        row.cells[1].width = Cm(9.75)
        row.height = Cm(2.0)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def generar_finiquito_docx(
    empresa, empleado, contrato,
    causal_codigo: str,
    fecha_termino: date,
    fecha_emision: date = None,
    cargo_nombre: str = "",
    ciudad: str = "Santiago",
    monto_dias_trabajados: int = 0,
    neto_dias: int = 0,
    rem_pendiente: int = 0,
    vacaciones_proporcionales: int = 0,
    indemnizacion_anos: int = 0,
    aviso_previo: int = 0,
    anos_servicio: int = 0,
    gratificacion: int = 0,
    dias_trabajados_mes: int = 0,
    desc_afp: int = 0,
    desc_salud: int = 0,
    desc_afc: int = 0,
    tasa_afp: float = 0.1144,
    indem_tiempo_servido: int = 0,
    descripcion_adicional: str = "",
    dias_ganados_vac: float = 0,
    dias_tomados_vac: float = 0,
    dias_pendientes_vac: float = 0,
    dias_calendario_vac: float = 0,
    dias_inhabiles_vac: float = 0,
    anticipo: int = 0,
) -> bytes:
    causal_info = CAUSALES_DESPIDO.get(causal_codigo, ("", causal_codigo, False, False))
    art_ref, causal_texto, tiene_indem, tiene_aviso = causal_info
    fecha_emision = fecha_emision or fecha_termino

    total = neto_dias + rem_pendiente + vacaciones_proporcionales + indemnizacion_anos + aviso_previo + indem_tiempo_servido - anticipo

    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)

    for section in doc.sections:
        section.top_margin    = Cm(2.0)
        section.bottom_margin = Cm(2.0)
        section.left_margin   = Cm(2.5)
        section.right_margin  = Cm(2.5)

    logo = _logo_bytes(getattr(empresa, "logo_url", None))
    if logo:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.add_run().add_picture(io.BytesIO(logo), height=Cm(1.6))

    _parrafo(doc, ["FINIQUITO DE CONTRATO DE TRABAJO"], bold_default=True,
             align=WD_ALIGN_PARAGRAPH.CENTER, space_after=4)

    ciudad_doc = getattr(empresa, "ciudad", None) or ciudad
    _parrafo(doc, [f"En {ciudad_doc}, a {_fecha_larga(fecha_emision)},"],
             align=WD_ALIGN_PARAGRAPH.LEFT, space_after=6)

    nombre_completo = f"{empleado.nombres} {empleado.apellido_paterno} {(empleado.apellido_materno or '')}".strip()
    razon = empresa.razon_social or ""
    rep_legal = getattr(empresa, "representante_legal", "") or ""
    rut_rep   = getattr(empresa, "rut_representante_legal", "") or ""
    # Construir domicilio completo desde los campos reales de la empresa
    partes_dom = [p for p in [
        getattr(empresa, "direccion", "") or "",
        ("comuna de " + empresa.comuna) if getattr(empresa, "comuna", None) else "",
        ("ciudad de " + empresa.ciudad) if getattr(empresa, "ciudad", None) else "",
    ] if p]
    domicilio = ", ".join(partes_dom) or "domicilio registrado"

    rep_texto = (f", representada por {rep_legal}" + (f", RUT {rut_rep}" if rut_rep else "")) if rep_legal else ""
    _parrafo(doc, [
        f"entre ", (razon, True), f", RUT {empresa.rut or ''}{rep_texto}, "
        f"con domicilio en {domicilio}, en adelante el EMPLEADOR; y don/doña ",
        (nombre_completo, True),
        f", cédula de identidad N° {empleado.rut or ''}, en adelante el TRABAJADOR, "
        "se celebra el siguiente finiquito de contrato de trabajo:",
    ], space_after=10)

    _parrafo(doc, [("PRIMERO:", True)], space_after=4)
    fi_str = _fecha_larga(contrato.fecha_inicio) if contrato.fecha_inicio else "la fecha de inicio del contrato"
    descripcion_adicional = _normalizar_espacios(descripcion_adicional)
    _parrafo(doc, [
        f"don/doña ", (nombre_completo, True),
        f" declara haber prestado servicios a ", (f'"{razon}"', True),
        f", en calidad de ", (cargo_nombre or "Trabajador/a", True),
        f", desde el {fi_str} hasta el {_fecha_larga(fecha_termino)}, "
        f"fecha de terminación de sus servicios por la causal establecida en el {art_ref} "
        "del Código del Trabajo, esto es: ",
        (f'"{causal_texto}".' + (f" {descripcion_adicional}" if descripcion_adicional else ""), True),
    ], space_after=10)

    _parrafo(doc, [("SEGUNDO:", True)], space_after=4)
    _parrafo(doc, [
        "El TRABAJADOR declara recibir en este acto la suma de ",
        (_clp(total), True),
        f" ({_numero_letras(total)} pesos), según el siguiente detalle:",
    ], space_after=6)

    items = []
    if monto_dias_trabajados > 0:
        label_dias = f"Remuneración imponible días trabajados ({dias_trabajados_mes} días)"
        if gratificacion > 0:
            label_dias += " incl. gratif. prop."
        items.append((label_dias, monto_dias_trabajados))
        items.append((f"  Menos AFP ({tasa_afp*100:.2f}%)", -desc_afp))
        items.append(("  Menos Salud (7,00%)", -desc_salud))
        items.append(("  Menos AFC (0,60%)", -desc_afc))
        items.append(("  Neto días trabajados", neto_dias))
    if rem_pendiente > 0:
        items.append((f"Colación y movilización proporcional — {dias_trabajados_mes} días (Art. 41 CT, no imponible)", rem_pendiente))
    if anticipo > 0:
        items.append(("Anticipo", -anticipo))
        items.append(("Total adeudado mes", neto_dias + rem_pendiente - anticipo))
    if vacaciones_proporcionales > 0:
        if dias_ganados_vac:
            label_vac = (
                f"Vacaciones proporcionales (Art. 67 y 73 CT) — "
                f"{dias_ganados_vac} días ganados − {dias_tomados_vac} tomados = "
                f"{dias_pendientes_vac} hábiles + {dias_inhabiles_vac} inhábiles = "
                f"{dias_calendario_vac} días calendario"
            )
        else:
            label_vac = "Vacaciones proporcionales (Art. 67 y 73 CT)"
        items.append((label_vac, vacaciones_proporcionales))
    if tiene_indem and indemnizacion_anos > 0:
        items.append((f"Indemnización por años de servicio (Art. 163 CT) — {anos_servicio} año(s)", indemnizacion_anos))
    if tiene_aviso and aviso_previo > 0:
        items.append(("Indemnización sustitutiva de aviso previo (Art. 161 CT)", aviso_previo))
    if indem_tiempo_servido > 0:
        items.append(("Indemnización por tiempo servido — Art. 163 bis CT (2,5 días/mes)", indem_tiempo_servido))

    tbl = doc.add_table(rows=len(items) + 2, cols=2)
    _set_table_light_borders(tbl)
    _cell_text(tbl.rows[0].cells[0], "CONCEPTO", bold=True, size=10, align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(tbl.rows[0].cells[1], "MONTO ($)", bold=True, size=10, align=WD_ALIGN_PARAGRAPH.CENTER)
    for i, (concepto, monto) in enumerate(items, 1):
        sub = concepto == "Total adeudado mes"
        _cell_text(tbl.rows[i].cells[0], concepto, bold=sub, size=10)
        texto_monto = _clp(abs(monto)) if monto >= 0 else f"({_clp(abs(monto))})"
        _cell_text(tbl.rows[i].cells[1], texto_monto, bold=sub, size=10, align=WD_ALIGN_PARAGRAPH.RIGHT)
    total_row = tbl.rows[len(items) + 1]
    _cell_text(total_row.cells[0], "TOTAL", bold=True, size=11, align=WD_ALIGN_PARAGRAPH.RIGHT)
    _cell_text(total_row.cells[1], _clp(total), bold=True, size=11, align=WD_ALIGN_PARAGRAPH.RIGHT)
    tbl.columns[0].width = Cm(12.5)
    tbl.columns[1].width = Cm(4.5)
    doc.add_paragraph()

    _parrafo(doc, [("TERCERO:", True)], space_after=4)
    _parrafo(doc, [
        "don/doña ", (nombre_completo, True),
        f" declara que durante todo el tiempo en que prestó servicios a ", (f'"{razon}"', True),
        " recibió correcta y oportunamente el total de las remuneraciones convenidas en su contrato "
        "de trabajo, reajustes legales, asignaciones familiares autorizadas, cotizaciones previsionales "
        "pagadas y todas las demás prestaciones que por ley o contrato le correspondían. Por lo anterior, "
        "no teniendo reclamo ni cargo alguno que formular en contra de ",
        (razon, True),
        ", le otorga el más amplio, total y definitivo finiquito, declaración que formula libre y "
        "espontáneamente, en cabal conocimiento de sus derechos.",
    ], space_after=10)

    _parrafo(doc, [("CUARTO — Cotizaciones Previsionales (Art. 162 CT):", True)], space_after=4)
    _parrafo(doc, [
        (razon, True),
        " declara que las cotizaciones previsionales y de salud de don/doña ",
        (nombre_completo, True),
        " se encuentran íntegramente pagadas hasta la fecha de término de la relación laboral, "
        "dando cumplimiento a lo dispuesto en el artículo 162 inciso 5° del Código del Trabajo.",
    ], space_after=10)

    _parrafo(doc, [("QUINTO — Ley N° 21.389 (Registro Deudores de Pensiones de Alimentos):", True)], space_after=4)
    _parrafo(doc, [
        (razon, True),
        " declara bajo juramento que no ha sido notificado de retención judicial por "
        "concepto de pensión de alimentos respecto de don/doña ", (nombre_completo, True),
        ", conforme a la Ley N° 21.389.",
    ], space_after=14)

    _parrafo(doc, [
        "NOTA LEGAL: El presente finiquito tendrá poder liberatorio una vez ratificado por don/doña ",
        (nombre_completo, True),
        " ante un Ministro de Fe (Inspector del Trabajo, Notario Público, Oficial del Registro Civil o "
        "Secretario Municipal), conforme al artículo 177 del Código del Trabajo. El plazo para reclamar "
        "ante la Inspección del Trabajo o Tribunales de Justicia es de 60 días hábiles desde la "
        "separación (Art. 168 CT).",
    ], space_after=12)

    _parrafo(doc, [
        "Para constancia firman las partes en dos ejemplares del mismo tenor y fecha, "
        "quedando un ejemplar en poder de cada parte.",
    ], space_after=20)

    firma = doc.add_table(rows=3, cols=2)
    _set_table_light_borders(firma)
    _cell_text(firma.rows[0].cells[0], "\n\n\n____________________________\nFirma Empleador",
               size=10, align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(firma.rows[0].cells[1], "\n\n\n____________________________\nFirma Trabajador",
               size=10, align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(firma.rows[1].cells[0], razon, bold=True, size=9, align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(firma.rows[1].cells[1], nombre_completo, size=9, align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(firma.rows[2].cells[0], f"RUT: {empresa.rut or ''}", size=9, align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(firma.rows[2].cells[1], f"RUT: {empleado.rut or ''}", size=9, align=WD_ALIGN_PARAGRAPH.CENTER)
    for row in firma.rows:
        row.cells[0].width = Cm(8.75)
        row.cells[1].width = Cm(8.75)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
