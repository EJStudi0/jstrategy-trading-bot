"""Centinela: compras por tramos en las caídas de Bitcoin (diseño, solo datos < FIN_DISEÑO).

Idea del dueño (2026-12-05): «ir comprando desde ya, aunque se espera que baje un poco más».
Centinela solo compra con tendencia; en un mercado bajista se queda fuera. Aquí se le añade una
reserva que compra a escalones según lo lejos que esté Bitcoin de su máximo histórico:

* Un escalón cada ``paso`` de caída desde ``inicio`` (p. ej. −30, −40, −50, −60, −70 %).
* Cada escalón compra ``reserva / n`` del patrimonio que había al empezar el episodio.
* Entre dos compras pasan al menos ``espera_dias`` (no se gasta todo en un desplome de un día).
* Lo comprado no tiene parada: es acumulación. Se suelta según la ``salida``:
  - ``relevo``: cuando la tendencia ya pide al menos ese peso, la tendencia se queda la posición.
  - ``recupera``: se guarda hasta que el precio vuelve a estar a menos de ``inicio / 2`` del máximo.

Peso final = máx(lo que pide Centinela tras su riesgo, peso de lo acumulado). Mismo motor de
backtest de Centinela (costes, banda, ejecución en la apertura siguiente).

RESULTADO DEL DISEÑO (2014-2023, 2026-12-05) — NO MEJORA A CENTINELA; la prueba (2024+) NO se ha gastado:
  Centinela actual             +45,6 %/año, peor caída −23 %, Sharpe 1,60
  tramos −30…−70 %, 75 %       +42,3 %/año, −60 %, 1,04   (relevo: +43,6, −55 %)
  solo muy hondo −60…−80, 45 % +47,8 %/año, −40 %, 1,47   (algo más de ganancia, el doble de caída)
  poca reserva 25 %            +41,9 %/año, −40 %, 1,43
Ninguna variante mejora la relación ganancia/caída: la tendencia de Centinela ya entra en la
recuperación, y la reserva aguanta enteros los mercados bajistas (2014-15, 2018, 2022).

Uso:  nice -n 19 .venv/bin/python -m investigacion.centinela_tramos
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from centinela import config, pipeline
from centinela.backtest.engine import run_backtest
from centinela.backtest.metrics import compute_metrics, max_drawdown
from centinela.cli import load_bars
from investigacion.comun import FIN_DISEÑO

INICIO_DISEÑO = "2014-01-01"  # tras el año de calentamiento de Centinela (datos desde 2013)
HORA_MS = 3_600_000


@dataclass(frozen=True)
class Tramos:
    inicio: float = 0.30      # caída desde el máximo en la que se compra el primer escalón
    paso: float = 0.10        # distancia entre escalones
    n: int = 5                # número de escalones
    reserva: float = 0.75     # fracción del patrimonio (al empezar el episodio) que se puede gastar
    espera_dias: float = 7.0
    salida: str = "recupera"  # "relevo" | "recupera"


class Acumulador:
    """Capa que envuelve el riesgo de Centinela y añade la reserva de compras por tramos."""

    def __init__(self, base, close: np.ndarray, t: Tramos):
        self.base, self.t = base, t
        self.ath = np.maximum.accumulate(close)
        self.qty = 0.0          # BTC atribuidos a la acumulación
        self.hechos = 0         # escalones ya comprados en este episodio
        self.e0 = 0.0           # patrimonio al empezar el episodio
        self.ultima_ms = -10**15
        self.compras: list[tuple] = []

    def on_close(self, ts_ms, equity, weight, raw_target, close, row):
        t = self.t
        base = self.base.on_close(ts_ms, equity, weight, raw_target, close, row)
        dd = 1.0 - close / self.ath[row]
        en_episodio = self.hechos > 0
        # fin del episodio
        if en_episodio:
            w_acc = self.qty * close / equity if equity > 0 else 0.0
            fin = (t.salida == "relevo" and base >= w_acc) or dd < t.inicio / 2
            if fin:
                self.qty, self.hechos, self.e0 = 0.0, 0, 0.0
        # nuevo escalón
        if self.hechos < t.n and dd >= t.inicio + self.hechos * t.paso \
                and ts_ms - self.ultima_ms >= t.espera_dias * 24 * HORA_MS:
            if self.hechos == 0:
                self.e0 = equity
            usd = t.reserva / t.n * self.e0
            self.qty += usd / close
            self.hechos += 1
            self.ultima_ms = ts_ms
            self.compras.append((ts_ms, close, dd, self.hechos))
        w_acc = min(self.qty * close / equity, 1.0) if equity > 0 else 0.0
        return max(base, w_acc)

    def stop_level(self):
        return float("nan") if self.qty > 0 else self.base.stop_level()

    def on_stop(self, ts_ms, price):
        self.base.on_stop(ts_ms, price)


def correr(cfg, bars, t: Tramos | None, desde, hasta):
    feats, target = pipeline.build_targets(cfg, bars)
    risk = pipeline.make_risk(cfg, bars, feats)
    hook = Acumulador(risk, bars["close"].to_numpy("float64"), t) if t else risk
    res = run_backtest(bars, target, cfg.backtest_config(), risk=hook, start=desde, end=hasta)
    return res, hook


def resumen(nombre, res) -> dict:
    m = compute_metrics(res.equity, res.weight, res.trades)
    eq = res.equity
    dd, *_ = max_drawdown(eq)
    años = (eq.index[-1] - eq.index[0]).days / 365.25
    cagr = (eq.iloc[-1] / eq.iloc[0]) ** (1 / años) - 1
    anual = eq.resample("YE").last().pct_change()
    anual.iloc[0] = eq.resample("YE").last().iloc[0] / eq.iloc[0] - 1
    return {"version": nombre, "cagr_%": round(cagr * 100, 1), "max_dd_%": round(dd * 100, 1),
            "final": round(eq.iloc[-1]), "peso_medio_%": round(res.weight.mean() * 100),
            "operaciones": len(res.trades), "sharpe": round(m.get("sharpe", np.nan), 2),
            **{f"{y.year}": round(v * 100) for y, v in anual.items()}}


def main():
    cfg = config.load("centinela.yaml")
    bars = load_bars(cfg)
    filas = []
    base, _ = correr(cfg, bars, None, INICIO_DISEÑO, FIN_DISEÑO)
    filas.append(resumen("Centinela actual", base))
    bh = base.benchmark
    filas.append(resumen("Comprar y mantener", type(base)(bh, pd.Series(1.0, bh.index), bh, base.trades.iloc[:0],
                                                          bh, base.config)))
    versiones = {
        "tramos recupera (fijada)": Tramos(),
        "tramos relevo": Tramos(salida="relevo"),
        # sensibilidad (no para elegir: para ver si el resultado depende de un número fino)
        "  inicio 25 %": Tramos(inicio=0.25),
        "  inicio 40 %": Tramos(inicio=0.40, n=4),
        "  paso 8 %": Tramos(paso=0.08, n=6),
        "  reserva 50 %": Tramos(reserva=0.50, n=3, paso=0.15),
        "  reserva 100 %": Tramos(reserva=1.0),
        "  espera 3 d": Tramos(espera_dias=3),
        "  espera 21 d": Tramos(espera_dias=21),
    }
    compras = {}
    for nombre, t in versiones.items():
        res, hook = correr(cfg, bars, t, INICIO_DISEÑO, FIN_DISEÑO)
        filas.append(resumen(nombre, res))
        compras[nombre] = hook.compras
    pd.set_option("display.width", 250)
    print(pd.DataFrame(filas).set_index("version").to_string())
    print("\nCompras de la versión fijada (diseño):")
    for ts, px, dd, k in compras["tramos recupera (fijada)"]:
        print(f"  {pd.Timestamp(ts, unit='ms'):%Y-%m-%d}  escalón {k}  precio {px:,.0f}  caída {dd:.0%}")


if __name__ == "__main__":
    main()
