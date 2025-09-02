# app/strategy/ema_engine.py
from __future__ import annotations
from dataclasses import dataclass
from typing import Optional
import pandas as pd

@dataclass
class Snapshot:
    symbol: str
    contract_id: str
    last_bar_time: pd.Timestamp
    prev_close: float
    curr_price: float
    ema50: float
    ema200: float
    prev_in_zone: bool
    curr_in_zone: bool
    color: str
    label: str
    signal: Optional[str]  # "LONG" / "SHORT" / None

def ema(series: pd.Series, n: int) -> pd.Series:
    return series.ewm(span=n, adjust=False, min_periods=n).mean()

def within_zone(price: float, ema50: float, ema200: float) -> bool:
    lo, hi = (ema50, ema200) if ema50 <= ema200 else (ema200, ema50)
    return lo <= price <= hi

def detect_signal_ema_reentry(df: pd.DataFrame) -> Optional[str]:
    """La misma lógica que usamos en el runner."""
    if len(df) < 205:
        return None
    d = df.copy()
    d["ema50"] = ema(d["close"], 50)
    d["ema200"] = ema(d["close"], 200)
    prev, curr = d.iloc[-2], d.iloc[-1]
    # LONG
    baseline = (prev["close"] > prev["ema50"]) and (prev["close"] > prev["ema200"])
    prev_pb  = (prev["close"] < prev["ema50"]) and (prev["close"] > prev["ema200"])
    reentry  = (curr["close"] > curr["ema50"]) and (curr["close"] > curr["ema200"])
    if baseline and prev_pb and reentry:
        return "LONG"
    # SHORT
    baseline_s = (prev["close"] < prev["ema50"]) and (prev["close"] < prev["ema200"])
    prev_pb_s  = (prev["close"] > prev["ema50"]) and (prev["close"] < prev["ema200"])
    reentry_s  = (curr["close"] < curr["ema50"]) and (curr["close"] < curr["ema200"])
    if baseline_s and prev_pb_s and reentry_s:
        return "SHORT"
    return None

def compute_snapshot(df: pd.DataFrame, symbol: str, contract_id: str) -> Optional[Snapshot]:
    """Devuelve un Snapshot con color/label/señal. Si no hay barras suficientes, devuelve None."""
    if df.empty or len(df) < 205:
        return None

    d = df.copy()
    d["ema50"]  = ema(d["close"], 50)
    d["ema200"] = ema(d["close"], 200)
    prev = d.iloc[-2]
    curr = d.iloc[-1]

    prev_close = float(prev["close"])
    curr_price = float(curr["close"])  # close de la barra (si es parcial, la tomamos como precio actual)
    e50 = float(curr["ema50"])
    e200 = float(curr["ema200"])

    prev_in = within_zone(prev_close, float(prev["ema50"]), float(prev["ema200"]))
    curr_in = within_zone(curr_price, e50, e200)

    # Colores (según tu consigna previa)
    if (not prev_in) and curr_in:
        color = "#f1c40f"
        label = f"Amarillo: Prev fuera, actual dentro [{min(e50,e200):.2f}-{max(e50,e200):.2f}]"
    elif curr_in and (prev_close < float(prev["ema50"])):
        color = "#2ecc71"
        label = "Verde: Prev < EMA50 y actual dentro"
    else:
        color = "#e74c3c"
        label = "Rojo: fuera o sin condición de verde/amarillo"

    sig = detect_signal_ema_reentry(df)
    return Snapshot(
        symbol=symbol,
        contract_id=contract_id,
        last_bar_time=pd.to_datetime(curr["datetime"], utc=True),
        prev_close=prev_close,
        curr_price=curr_price,
        ema50=e50,
        ema200=e200,
        prev_in_zone=prev_in,
        curr_in_zone=curr_in,
        color=color,
        label=label,
        signal=sig,
    )
