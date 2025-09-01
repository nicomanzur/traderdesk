from __future__ import annotations
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, Optional

import pandas as pd

from app.core.db import insert_run, insert_trade

REQUIRED_COLS = {"datetime", "open", "high", "low", "close", "volume"}

def _load_csv(csv_path: Path) -> pd.DataFrame:
    df = pd.read_csv(csv_path)
    cols = set(c.lower() for c in df.columns)
    # Normalizamos nombres a minúsculas
    df.columns = [c.lower() for c in df.columns]
    if not REQUIRED_COLS.issubset(set(df.columns)):
        raise ValueError(f"El CSV debe contener columnas: {sorted(REQUIRED_COLS)}. Tiene: {sorted(cols)}")
    # Parseo de fecha
    df["datetime"] = pd.to_datetime(df["datetime"], utc=False, errors="coerce")
    df = df.dropna(subset=["datetime"]).sort_values("datetime").reset_index(drop=True)
    return df

def run_backtest(csv_path: Path, *, fast: int = 10, slow: int = 20, symbol: Optional[str] = None) -> Dict[str, Any]:
    """
    Backtest simple: cruce de medias móviles (SMA fast cruza arriba de SMA slow = entrada long; cruza abajo = salida).
    - 1 sola posición a la vez, qty=1, entrada/salida al 'close' de la vela.
    """
    if slow <= fast:
        raise ValueError("Parametro inválido: slow debe ser mayor que fast (ej: fast=10, slow=20).")

    started_at = datetime.now().isoformat(timespec="seconds")

    df = _load_csv(Path(csv_path)).copy()
    if symbol is None:
        symbol = df["symbol"].iloc[0] if "symbol" in df.columns else "SYMB"

    df["sma_fast"] = df["close"].rolling(fast, min_periods=fast).mean()
    df["sma_slow"] = df["close"].rolling(slow, min_periods=slow).mean()

    position_open = False
    entry_price = None
    entry_time = None
    trades = []

    # Recorremos desde el segundo índice válido para tener prev y curr
    for i in range(1, len(df)):
        prev = df.iloc[i-1]
        curr = df.iloc[i]

        # Señales (solo cuando hay valores SMA disponibles)
        if pd.notna(prev["sma_fast"]) and pd.notna(prev["sma_slow"]) and pd.notna(curr["sma_fast"]) and pd.notna(curr["sma_slow"]):
            # Entrada: cruce fast arriba slow
            if not position_open and (prev["sma_fast"] <= prev["sma_slow"]) and (curr["sma_fast"] > curr["sma_slow"]):
                position_open = True
                entry_price = float(curr["close"])
                entry_time = curr["datetime"]

            # Salida: cruce fast abajo slow
            elif position_open and (curr["sma_fast"] < curr["sma_slow"]):
                exit_price = float(curr["close"])
                exit_time = curr["datetime"]
                pnl = exit_price - entry_price  # qty=1
                trades.append({
                    "timestamp_entry": entry_time.isoformat(),
                    "timestamp_exit": exit_time.isoformat(),
                    "symbol": symbol,
                    "side": "LONG",
                    "qty": 1,
                    "entry_price": entry_price,
                    "exit_price": exit_price,
                    "pnl": pnl,
                    "strategy": f"MA_CROSS_{fast}_{slow}"
                })
                position_open = False
                entry_price = None
                entry_time = None

    # Si quedó abierta, la cerramos en la última vela
    if position_open and entry_price is not None:
        last = df.iloc[-1]
        exit_price = float(last["close"])
        exit_time = last["datetime"]
        pnl = exit_price - entry_price
        trades.append({
            "timestamp_entry": entry_time.isoformat(),
            "timestamp_exit": exit_time.isoformat(),
            "symbol": symbol,
            "side": "LONG",
            "qty": 1,
            "entry_price": entry_price,
            "exit_price": exit_price,
            "pnl": pnl,
            "strategy": f"MA_CROSS_{fast}_{slow}"
        })

    total_trades = len(trades)
    net_pnl = float(sum(t["pnl"] for t in trades)) if trades else 0.0
    wins = sum(1 for t in trades if t["pnl"] > 0)
    win_rate = (wins / total_trades) * 100.0 if total_trades > 0 else 0.0

    # Guardamos en DB (run + trades)
    run_id = insert_run({
        "started_at": started_at,
        "finished_at": datetime.now().isoformat(timespec="seconds"),
        "strategy": "MA_CROSS",
        "params": {"fast": fast, "slow": slow, "csv": str(csv_path)},
        "total_trades": total_trades,
        "win_rate": round(win_rate, 2),
        "net_pnl": round(net_pnl, 2),
    })

    for t in trades:
        insert_trade(run_id, t)

    return {
        "run_id": run_id,
        "total_trades": total_trades,
        "win_rate": round(win_rate, 2),
        "net_pnl": round(net_pnl, 2),
        "symbol": symbol,
    }

# app/backtest/engine.py  (al final del archivo, debajo de lo existente)
from typing import Dict, Any
from app.strategies import get_strategy
from app.core.db import insert_run, insert_trade
from pathlib import Path
import pandas as pd
from datetime import datetime

def _load_csv_generic(csv_path: Path) -> pd.DataFrame:
    df = pd.read_csv(csv_path)
    df.columns = [c.lower() for c in df.columns]
    # Requisitos mínimos
    required = {"datetime", "open", "high", "low", "close", "volume"}
    if not required.issubset(set(df.columns)):
        raise ValueError(f"El CSV debe contener columnas: {sorted(required)}")
    df["datetime"] = pd.to_datetime(df["datetime"], utc=False, errors="coerce")
    df = df.dropna(subset=["datetime"]).sort_values("datetime").reset_index(drop=True)
    return df

def run_backtest_with_strategy(csv_path: Path, strategy_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
    StrategyCls = get_strategy(strategy_name)
    if StrategyCls is None:
        raise ValueError(f"Estrategia '{strategy_name}' no encontrada.")

    started_at = datetime.now().isoformat(timespec="seconds")
    df = _load_csv_generic(Path(csv_path))
    df = StrategyCls.prepare_df(df, params)
    trades = StrategyCls.generate_trades(df, params)

    total_trades = len(trades)
    net_pnl = float(sum(t["pnl"] for t in trades)) if trades else 0.0
    wins = sum(1 for t in trades if t["pnl"] > 0)
    win_rate = (wins / total_trades) * 100.0 if total_trades > 0 else 0.0

    run_id = insert_run({
        "started_at": started_at,
        "finished_at": datetime.now().isoformat(timespec="seconds"),
        "strategy": strategy_name,
        "params": params,
        "total_trades": total_trades,
        "win_rate": round(win_rate, 2),
        "net_pnl": round(net_pnl, 2),
    })

    for t in trades:
        insert_trade(run_id, t)

    symbol = df["symbol"].iloc[0] if "symbol" in df.columns else "SYMB"
    return {
        "run_id": run_id,
        "total_trades": total_trades,
        "win_rate": round(win_rate, 2),
        "net_pnl": round(net_pnl, 2),
        "symbol": symbol,
    }
