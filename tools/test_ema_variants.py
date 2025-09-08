# tools/test_ema_variants.py
from __future__ import annotations

import os, sys, math, csv, pathlib
from datetime import datetime, timezone
from typing import Optional
import pandas as pd
import numpy as np

# ====== Intentar TA-Lib (preferido). Si no está, fallback a pandas ======
try:
    import talib as ta
    HAVE_TALIB = True
except Exception:
    HAVE_TALIB = False
    print("[WARN] TA-Lib no está instalado. Uso fallback con pandas (adjust=False).")

# Hacer que 'app' sea importable al ejecutar desde la raíz
sys.path.append(os.path.abspath("."))

from zoneinfo import ZoneInfo
from app.brokers.projectx_api import ProjectXClient

# ====== Config Fijada al Combo: ta-sma9-ETH-RTHEND16:15-PARTfalse-W1200 ======
BAR_MINUTES        = 15
CHART_SESSION      = "ETH"      # usamos 24x5; no filtramos RTH en este test
RTH_START          = "09:30"    # no se usa si ETH
RTH_END            = "16:15"    # no se usa si ETH
REQUIRED_BARS      = 205
WARMUP_BARS        = 1200       # histórico amplio
LOOKBACK_DAYS      = 30
FORCE_LIVE         = os.getenv("FORCE_LIVE", "").lower() in ("1","true","yes")  # respeta tu .env si está

NY = ZoneInfo("America/New_York")

# ContractIds por .env (opcional, si no, resolvemos por búsqueda)
CONTRACT_ID_MNQ = os.getenv("CONTRACT_ID_MNQ", "").strip() or os.getenv("CONTRACT_ID_NQ", "").strip()
CONTRACT_ID_ES  = os.getenv("CONTRACT_ID_ES", "").strip()

SYNONYMS = {
    "MNQ": ["MNQ", "MICRO NASDAQ", "MICRO E-MINI NASDAQ", "NQ", "E-MINI NASDAQ"],
    "ES":  ["ES", "E-mini S&P", "S&P 500", "E-MINI S&P"],
}

LOG_DIR = pathlib.Path("logs")
LOG_DIR.mkdir(parents=True, exist_ok=True)

# ====== Helpers de EMA/SMA ======
def ema_ta(series: pd.Series, period: int) -> pd.Series:
    """
    EMA 'TA-style' (recursiva).
    - Si hay TA-Lib: ta.EMA (α=2/(n+1), primeras period-1 = NaN)
    - Si no hay TA-Lib: pandas ewm(adjust=False, min_periods=period)
    """
    s = pd.Series(series, dtype="float64")
    if HAVE_TALIB:
        out = ta.EMA(s.to_numpy(), timeperiod=period)
        return pd.Series(out, index=s.index, dtype="float64")
    return s.ewm(span=period, adjust=False, min_periods=period).mean()

def sma(series: pd.Series, length: int) -> pd.Series:
    return pd.Series(series, dtype="float64").rolling(length, min_periods=1).mean()

# ====== Datos ======
def _needed_days(required_bars: int, bar_minutes: int, buffer_days: int = 4) -> int:
    days = math.ceil(required_bars * bar_minutes / (24 * 60))
    return max(days + buffer_days, 7)

def resolve_contract_id(px: ProjectXClient, symbol: str) -> Optional[str]:
    sym = symbol.upper().strip()
    if sym in ("MNQ","NQ") and CONTRACT_ID_MNQ:
        return CONTRACT_ID_MNQ
    if sym == "ES" and CONTRACT_ID_ES:
        return CONTRACT_ID_ES

    texts = SYNONYMS.get(sym, [sym])
    for t in texts:
        try:
            contracts = px.search_contracts(t, live=FORCE_LIVE)
            if not contracts:
                continue
            active = [c for c in contracts if c.get("activeContract")] or contracts
            cid = active[0].get("id")
            if cid:
                return cid
        except Exception:
            continue
    return None

def fetch_15m_closed_bars(px: ProjectXClient, contract_id: str, limit: int) -> pd.DataFrame:
    bars = px.retrieve_bars(
        contract_id=contract_id,
        live=FORCE_LIVE,
        unit=2,                 # Minute
        unit_number=BAR_MINUTES,
        include_partial=False,  # solo velas CERRADAS
        limit=limit,
        lookback_days=max(LOOKBACK_DAYS, _needed_days(REQUIRED_BARS, BAR_MINUTES)),
    )
    if not bars:
        return pd.DataFrame()
    df = pd.DataFrame(bars).rename(columns={
        "t":"datetime","o":"open","h":"high","l":"low","c":"close","v":"volume"
    })
    df["datetime"] = pd.to_datetime(df["datetime"], utc=True)
    df = df.sort_values("datetime").reset_index(drop=True)

    # Combo es ETH => no filtramos RTH. (Si quisieras RTH, filtra acá.)
    return df

def print_alignment(df: pd.DataFrame, symbol: str):
    if df.empty:
        return
    tail = df.tail(12)["datetime"].dt.tz_convert(NY)
    hhmm = tail.dt.strftime("%Y-%m-%d %H:%M")
    bad = [t for t in tail if t.minute % 15 != 0]
    print(f"[{symbol}] últimas 12 velas 15m (NY): " + ", ".join(hhmm.tolist()))
    if bad:
        print(f"[{symbol}] ALERTA: timestamps no alineados a múltiplos de 15m: {[t.strftime('%H:%M') for t in bad]}")

# ====== Runner ======
def run_for_symbol(px: ProjectXClient, symbol: str) -> None:
    cid = resolve_contract_id(px, symbol)
    if not cid:
        print(f"[{symbol}] ERROR: no pude resolver contractId")
        return

    df = fetch_15m_closed_bars(px, cid, limit=WARMUP_BARS)
    n = len(df)
    if n < REQUIRED_BARS:
        print(f"[{symbol}] Datos insuficientes {n}/{REQUIRED_BARS} ({BAR_MINUTES}m)")
        return

    print_alignment(df, symbol)

    close = pd.Series(df["close"], dtype="float64")
    ema50  = ema_ta(close, 50)
    ema200 = ema_ta(close, 200)
    ema200_sma9 = sma(ema200, 9)  # suavizado visual (SMA 9) de la EMA200

    last_ts = df["datetime"].iloc[-1].isoformat().replace("+00:00", "Z")
    print(f"\n=== {symbol} -> {cid} ({BAR_MINUTES}m, {CHART_SESSION}) ===")
    print(f"Última vela cerrada: {last_ts}")
    print(f"Close:            {close.iloc[-1]:.2f}")
    print(f"EMA50 (TA):       {ema50.iloc[-1]:.2f}")
    print(f"EMA200 base (TA): {ema200.iloc[-1]:.2f}")
    print(f"EMA200* SMA(9):   {ema200_sma9.iloc[-1]:.2f}   # smoothing visual")

    # Guardar CSV (una sola fila, última)
    out_csv = LOG_DIR / f"ema_variants_{symbol}_ta_sma9_eth.csv"
    with out_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["symbol","contract_id","timestamp_utc","close","ema50","ema200_base","ema200_sma9"])
        w.writerow([
            symbol, cid, last_ts,
            f"{close.iloc[-1]:.2f}",
            f"{ema50.iloc[-1]:.2f}",
            f"{ema200.iloc[-1]:.2f}",
            f"{ema200_sma9.iloc[-1]:.2f}",
        ])
    print(f"[{symbol}] CSV => {out_csv}")

def main():
    px = ProjectXClient()
    px.login_with_key()

    for sym in ("MNQ","ES"):
        run_for_symbol(px, sym)

if __name__ == "__main__":
    main()
