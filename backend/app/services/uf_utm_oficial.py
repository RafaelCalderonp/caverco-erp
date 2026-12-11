"""UF del último día del mes y UTM del mes, desde mindicador.cl (valores
oficiales del Banco Central y del SII). Previred usa la UF del último día del
mes de remuneraciones para convertir los planes de Isapre en UF."""
import calendar
import logging
from datetime import date
from decimal import Decimal

import httpx

log = logging.getLogger(__name__)
_BASE = "https://mindicador.cl/api"


def ultimo_dia(periodo: str) -> date:
    y, m = int(periodo[:4]), int(periodo[5:7])
    return date(y, m, calendar.monthrange(y, m)[1])


async def _valor(indicador: str, fecha: date) -> Decimal | None:
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(f"{_BASE}/{indicador}/{fecha:%d-%m-%Y}")
            r.raise_for_status()
            serie = r.json().get("serie") or []
        for item in serie:
            f = str(item.get("fecha", ""))[:10]
            # UF: exactamente ese día. UTM: valor mensual, basta que sea el mismo mes.
            if f == fecha.isoformat() or (indicador == "utm" and f[:7] == fecha.isoformat()[:7]):
                return Decimal(str(item["valor"]))
    except Exception as e:
        log.warning("No se pudo obtener %s al %s desde mindicador.cl: %r", indicador, fecha, e)
    return None


async def uf_ultimo_dia(periodo: str) -> Decimal | None:
    return await _valor("uf", ultimo_dia(periodo))


async def utm_del_mes(periodo: str) -> Decimal | None:
    y, m = int(periodo[:4]), int(periodo[5:7])
    return await _valor("utm", date(y, m, 1))


MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
         "septiembre", "octubre", "noviembre", "diciembre"]


def _textos(raw) -> list[str]:
    if isinstance(raw, dict):
        return [t for v in raw.values() for t in _textos(v)]
    if isinstance(raw, list):
        return [t for v in raw for t in _textos(v)]
    return [str(raw).lower()] if raw is not None else []


def previred_publica_periodo(raw: dict | None, periodo: str) -> tuple[bool, bool]:
    """Indica si los indicadores obtenidos de Previred corresponden al período:
    la UF "al <último día> de <mes>" y la UTM de "<mes> <año>". Si Previred aún
    no publicó el mes, traerá las fechas del mes anterior y no calzará."""
    if not raw:
        return False, False
    y, m = int(periodo[:4]), int(periodo[5:7])
    textos = _textos(raw)
    dia = ultimo_dia(periodo).day
    uf_ok = any(f"{dia} de {MESES[m-1]}" in t for t in textos)
    utm_ok = any(f"{MESES[m-1]} {y}" in t or f"{MESES[m-1]} del {y}" in t for t in textos)
    return uf_ok, utm_ok
