"""El laboratorio del agente: mide una variante de los parámetros de Jorge frente a los que usa ahora.

- Con el DISEÑO (antes de `comun.FIN_DISEÑO`) cuando lo pide el agente, las veces que quiera dentro de su tope.
- Con la PRUEBA (desde `comun.FIN_DISEÑO`) una sola vez por idea, y solo cuando el dueño lo pulsa en el panel.
  Quien guarda esa «una vez» es `bot/agente.py`; aquí solo se mide.

Solo se pueden cambiar los parámetros de `CAMBIABLES` y dentro de sus márgenes: el simulador es el mismo que
mide a Jorge (`validacion.simular`, con comisión, deslizamiento y financiación), así que lo que no sea un
parámetro (una regla nueva) no se puede probar aquí: va a la lista de ideas y se programa aparte.

La regla para decir «mejora» se fijó ANTES de medir nada (2026-12-06) y es la misma en diseño y en prueba:
  - Sharpe al menos 0,10 por encima,
  - peor caída como mucho 2 puntos más honda,
  - meses en positivo como mucho 3 puntos menos,
  - y gana (rendimiento del año ≥ el de ahora) en más de la mitad de los años.

Se ejecuta en un proceso aparte, con prioridad baja, para que no frene al bot:
    python -m investigacion.laboratorio_agente < {"ajustes": {...}, "cambios": {...}, "tramo": "diseño"}
"""
from __future__ import annotations

import json
import math
import sys
from dataclasses import replace

UNIVERSO = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
            "DOGEUSDT", "ADAUSDT", "AVAXUSDT", "LINKUSDT", "LTCUSDT")

# nombre -> (mínimo, máximo) para números; True para sí/no; el resto, a mano en `validar_cambios`.
CAMBIABLES = {
    "rodaje_dias": (30, 365), "vol_moneda": (0.10, 1.50), "dias_vol": (7, 120), "vol_minima": (0.05, 0.50),
    "tope_base": (0.10, 0.90), "vol_cartera": (0.05, 0.60), "dias_cov": (15, 180), "escala_max": (1.0, 5.0),
    "cobertura_max": (1.0, 2.0), "apalancamiento": (1.0, 2.0), "banda_base": (0.05, 0.80),
    "banda_cobertura": (0.02, 0.40), "banda_sin_base": (0.05, 0.50),
    "filtro_ancla": True,
    "modo": ("base_cubierta", "perpetuos"),
    "cruces": "pares de días [rápida, lenta], 1 ≤ rápida < lenta ≤ 120, de 1 a 8 pares",
    "rupturas": "días de canal, de 2 a 120, de 1 a 6",
    "simbolos": "subconjunto de las 10 monedas, al menos 2 y con BTCUSDT (va primera: es el ancla)",
}

COLS = ("cagr_pct", "vol_pct", "sharpe", "max_dd_pct", "meses_positivos_pct", "peor_mes_pct", "peor_12m_pct",
        "dias_bajo_maximo", "coste_anual_pct", "financiacion_anual_pct", "neto_medio")
MEJORA = {"sharpe": 0.10, "caida_pts": 2.0, "meses_pts": 3.0}


def validar_cambios(cambios) -> dict:
    """Lo que no cumple vuelve como ValueError, con el motivo en llano."""
    if not isinstance(cambios, dict) or not cambios:
        raise ValueError("faltan los cambios: un diccionario parámetro -> valor")
    if len(cambios) > 4:
        raise ValueError("como mucho 4 parámetros a la vez: si no, no se sabe qué mejoró")
    limpio = {}
    for k, v in cambios.items():
        regla = CAMBIABLES.get(k)
        if regla is None:
            raise ValueError(f"'{k}' no se puede cambiar aquí; se puede: {', '.join(CAMBIABLES)}")
        if regla is True:
            if not isinstance(v, bool):
                raise ValueError(f"'{k}' es sí o no (true/false)")
            limpio[k] = v
        elif k == "modo":
            if v not in regla:
                raise ValueError(f"'modo' es {' o '.join(regla)}")
            limpio[k] = v
        elif k == "cruces":
            try:
                pares = tuple((int(a), int(b)) for a, b in v)
            except (TypeError, ValueError):
                raise ValueError("'cruces' es una lista de pares [rápida, lenta]") from None
            if not 1 <= len(pares) <= 8 or not all(1 <= a < b <= 120 for a, b in pares):
                raise ValueError(f"'cruces': {regla}")
            limpio[k] = tuple(sorted(set(pares)))
        elif k == "rupturas":
            try:
                dias = tuple(sorted({int(x) for x in v}))
            except (TypeError, ValueError):
                raise ValueError("'rupturas' es una lista de días") from None
            if not 1 <= len(dias) <= 6 or not all(2 <= x <= 120 for x in dias):
                raise ValueError(f"'rupturas': {regla}")
            limpio[k] = dias
        elif k == "simbolos":
            if not isinstance(v, (list, tuple)):
                raise ValueError(f"'simbolos': {regla}")
            s = [str(x).upper() for x in v]
            if len(set(s)) < 2 or "BTCUSDT" not in s or not set(s) <= set(UNIVERSO):
                raise ValueError(f"'simbolos': {regla}")
            limpio[k] = ("BTCUSDT",) + tuple(x for x in UNIVERSO if x in s and x != "BTCUSDT")
        else:
            lo, hi = regla
            try:
                x = float(v)
            except (TypeError, ValueError):
                raise ValueError(f"'{k}' es un número") from None
            if not (math.isfinite(x) and lo <= x <= hi):
                raise ValueError(f"'{k}' va de {lo:g} a {hi:g}")
            limpio[k] = x
    return limpio


def _n(x) -> str:
    return f"{x:g}".replace(".", ",")


def veredicto(base: dict, var: dict) -> dict:
    """La regla de «mejora», fijada antes de medir. Devuelve si mejora y por qué no, en llano."""
    mb, mv = base["metricas"], var["metricas"]
    anios = sorted(set(base["por_anio"]) & set(var["por_anio"]))
    gana = sum(var["por_anio"][a] >= base["por_anio"][a] for a in anios)
    fallos = []
    if mv["sharpe"] < mb["sharpe"] + MEJORA["sharpe"]:
        fallos.append(f"Sharpe {_n(mv['sharpe'])} frente a {_n(mb['sharpe'])} (hace falta +{_n(MEJORA['sharpe'])})")
    if mv["max_dd_pct"] < mb["max_dd_pct"] - MEJORA["caida_pts"]:
        fallos.append(f"peor caída {_n(mv['max_dd_pct'])} % frente a {_n(mb['max_dd_pct'])} %")
    if mv["meses_positivos_pct"] < mb["meses_positivos_pct"] - MEJORA["meses_pts"]:
        fallos.append(f"meses en positivo {_n(mv['meses_positivos_pct'])} % frente a {_n(mb['meses_positivos_pct'])} %")
    if not gana * 2 > len(anios):
        fallos.append(f"gana solo {gana} de {len(anios)} años")
    return {"mejora": not fallos, "fallos": fallos, "anios_ganados": gana, "anios": len(anios)}


def medir(ajustes: dict, cambios: dict, tramo: str) -> dict:
    from bot import config
    from investigacion import comun
    from investigacion.validacion import simular

    if tramo not in ("diseño", "prueba"):
        raise ValueError("tramo: diseño o prueba")
    desde, hasta = (None, comun.FIN_DISEÑO) if tramo == "diseño" else (comun.FIN_DISEÑO, None)
    p0 = config.parametros(ajustes)
    p1 = replace(p0, **validar_cambios(cambios))

    def uno(p):
        r = simular(p, desde, hasta)
        m = r.metricas()
        return {"metricas": {k: m[k] for k in COLS},
                "por_anio": {str(a): float(x) for a, x in r.por_anio()["rend_pct"].items()},
                "desde": str(r.fechas[0].date()), "hasta": str(r.fechas[-1].date())}

    base, var = uno(p0), uno(p1)
    return {"tramo": tramo, "ahora": base, "variante": var, "veredicto": veredicto(base, var)}


if __name__ == "__main__":
    try:
        pet = json.load(sys.stdin)
        print(json.dumps({"ok": medir(pet.get("ajustes") or {}, pet.get("cambios"), pet.get("tramo"))}, ensure_ascii=False))
    except ValueError as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False))
