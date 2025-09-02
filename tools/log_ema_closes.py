# tools/log_ema_closes.py
from __future__ import annotations
import sys, pathlib, time, os, csv
from typing import Dict, Optional
import pandas as pd
from datetime import datetime, timezone

# --- path al repo ---
ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.brokers.projectx_api import ProjectXClient

# Intentar usar tu util de EMA (si existe); si no, fallback a pandas.ewm
try:
    from app.indicators.ema import ema as ema_ind
except Exception:
    def ema_ind(series: pd.Series, n: int, mode: str | None = None) -> pd.Series:
        # Igual a lo que tenías: ewm con min_periods=n
        return pd.Series(series, dtype="float64").ewm(span=n, adjust=False, min_periods=n).mean()


# -------- Config por ENV --------
BAR_MINUTES = int(os.getenv("BAR_MINUTES", "15"))
LOOKBACK_DAYS = int(os.getenv("BARS_LOOKBACK_DAYS", "14"))  # más días para EMA200 estable
WARMUP_BARS = int(os.getenv("WARMUP_BARS", "1000"))
INCLUDE_PARTIAL = os.getenv("INCLUDE_PARTIAL_BARS", "false").lower() in ("1", "true", "yes")

# Contract IDs: tomamos MNQ/ES desde .env
CID_MNQ = os.getenv("CONTRACT_ID_MNQ", "").strip() or os.getenv("CONTRACT_ID_NQ", "").strip()
CID_ES  = os.getenv("CONTRACT_ID_ES", "").strip()

# Dónde guardar logs
LOG_DIR = pathlib.Path(os.getenv("EMA_LOG_DIR", "logs"))
LOG_DIR.mkdir(parents=True, exist_ok=True)

FILES = {
    "MNQ": LOG_DIR / "ema_MNQ.csv",
    "ES":  LOG_DIR / "ema_ES.csv",
}

def _df_from_bars(bars) -> pd.DataFrame:
    if not bars:
        return pd.DataFrame()
    df = pd.DataFrame(bars).rename(columns={"t":"datetime","o":"open","h":"high","l":"low","c":"close","v":"volume"})
    df["datetime"] = pd.to_datetime(df["datetime"], utc=True)
    return df.sort_values("datetime").reset_index(drop=True)

def _load_last_logged_ts(path: pathlib.Path) -> Optional[pd.Timestamp]:
    if not path.exists():
        return None
    try:
        # leer última línea rápido
        with path.open("r", encoding="utf-8") as f:
            last = None
            for line in f:
                if line.strip():
                    last = line
        if not last or last.startswith("timestamp"):
            return None
        # formato: timestamp,symbol,contractId,close,ema50,ema200,bars
        ts_str = last.split(",")[0].strip()
        return pd.to_datetime(ts_str, utc=True)
    except Exception:
        return None

def _append_row(path: pathlib.Path, row: Dict[str, str]) -> None:
    exists = path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if not exists:
            w.writerow(["timestamp_utc","symbol","contract_id","close","ema50","ema200","bars"])
        w.writerow([
            row["timestamp_utc"], row["symbol"], row["contract_id"],
            row["close"], row["ema50"], row["ema200"], row["bars"]
        ])

def _fmt_utc(ts: pd.Timestamp) -> str:
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    else:
        ts = ts.tz_convert("UTC")
    return ts.replace(microsecond=0).isoformat().replace("+00:00", "Z")

def process_symbol(px: ProjectXClient, symbol: str, contract_id: str) -> None:
    """
    Descarga barras cerradas (includePartialBar = False), calcula EMA50/200 y
    si la última vela cerrada es nueva vs el archivo, la agrega.
    """
    bars = px.retrieve_bars(
        contract_id=contract_id,
        live=False,                       # histórico/practice
        unit=2,                           # minute
        unit_number=BAR_MINUTES,          # 15m por default
        include_partial=False,            # SOLO VELAS CERRADAS
        limit=WARMUP_BARS,
        lookback_days=LOOKBACK_DAYS,
    )
    df = _df_from_bars(bars)
    if df.empty:
        print(f"[{symbol}] WARN: sin barras")
        return

    # Calcular EMAs
    df["ema50"]  = ema_ind(df["close"], 50)
    df["ema200"] = ema_ind(df["close"], 200)

    if pd.isna(df["ema200"].iloc[-1]):
        print(f"[{symbol}] Aún sin suficientes barras para EMA200 (n={len(df)})")
        return

    last_row = df.iloc[-1]
    last_close_ts = pd.to_datetime(last_row["datetime"], utc=True)

    # Evitar duplicados: comparar con última marca en archivo
    log_path = FILES[symbol]
    last_logged_ts = _load_last_logged_ts(log_path)
    if last_logged_ts is not None and last_close_ts <= last_logged_ts:
        # Nada nuevo que loguear
        return

    # Armar fila
    out = {
        "timestamp_utc": _fmt_utc(last_close_ts),
        "symbol": symbol,
        "contract_id": contract_id,
        "close": f"{float(last_row['close']):.2f}",
        "ema50": f"{float(last_row['ema50']):.2f}",
        "ema200": f"{float(last_row['ema200']):.2f}",
        "bars": str(len(df)),
    }
    _append_row(log_path, out)

    print(f"[{symbol}] LOG {out['timestamp_utc']} close={out['close']} ema50={out['ema50']} ema200={out['ema200']}  -> {log_path.name}")

def main():
    if not CID_MNQ or not CID_ES:
        print("ERROR: faltan CONTRACT_ID_MNQ y/o CONTRACT_ID_ES en .env")
        print("Ej.: CONTRACT_ID_MNQ=CON.F.US.MNQ.U25  CONTRACT_ID_ES=CON.F.US.EP.U25")
        sys.exit(1)

    px = ProjectXClient()
    px.login_with_key()

    print("=== EMA logger (15m, velas cerradas) ===")
    print(f"MNQ -> {CID_MNQ}")
    print(f"ES  -> {CID_ES}")
    print(f"Log dir: {LOG_DIR.resolve()}")
    print("Escribiendo filas SOLO cuando haya una vela nueva cerrada...")

    # Loop: chequea cada 10s si hay una nueva vela cerrada
    while True:
        try:
            process_symbol(px, "MNQ", CID_MNQ)
            process_symbol(px, "ES",  CID_ES)
        except KeyboardInterrupt:
            print("\nInterrumpido por usuario.")
            break
        except Exception as e:
            print("[LOGGER][ERR]", e)
        time.sleep(10)

if __name__ == "__main__":
    main()
