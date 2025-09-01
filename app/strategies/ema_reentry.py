# app/strategies/ema_reentry.py
from __future__ import annotations
from typing import Dict, Any, List, Optional
import pandas as pd

from app.strategies.base import StrategyBase, Trade

def _time_to_minutes(s: str) -> int:
    # "HH:MM" -> minutos desde medianoche
    hh, mm = s.split(":")
    return int(hh) * 60 + int(mm)

def _allowed_time(ts: pd.Timestamp, start_min: int, end_min: int) -> bool:
    m = ts.hour * 60 + ts.minute
    return start_min <= m <= end_min

class EmaReentryStrategy(StrategyBase):
    name = "EMA_REENTRY"

    @staticmethod
    def default_params() -> Dict[str, Any]:
        return {
            "ema_fast": 50,
            "ema_slow": 200,
            "tp_points": 60.0,
            "sl_points": 30.0,
            "window_start": "09:30",
            "window_end": "13:30",
            "enable_long": True,
            "enable_short": True,
            "max_prev_candle_range": None,  # p.ej. 120 (puntos) o None
            "flat_time": None,              # p.ej. "16:15" para cerrar todo
            "hit_priority": "sl_first",     # "sl_first" (conservador) o "tp_first"
        }

    @staticmethod
    def prepare_df(df: pd.DataFrame, params: Dict[str, Any]) -> pd.DataFrame:
        df = df.copy()
        # Normalizamos columnas
        df.columns = [c.lower() for c in df.columns]
        # Fecha
        df["datetime"] = pd.to_datetime(df["datetime"], utc=False, errors="coerce")
        df = df.dropna(subset=["datetime"]).sort_values("datetime").reset_index(drop=True)

        # EMAs
        ef = int(params.get("ema_fast", 50))
        es = int(params.get("ema_slow", 200))
        df["ema_fast"] = df["close"].rolling(ef, min_periods=ef).mean()
        df["ema_slow"] = df["close"].rolling(es, min_periods=es).mean()

        # Rango previa
        df["prev_range"] = (df["high"].shift(1) - df["low"].shift(1)).abs()

        return df

    @staticmethod
    def generate_trades(df: pd.DataFrame, params: Dict[str, Any]) -> List[Trade]:
        trades: List[Trade] = []
        if df.empty:
            return trades

        # Params
        tp = float(params.get("tp_points", 60.0))
        sl = float(params.get("sl_points", 30.0))
        start_min = _time_to_minutes(params.get("window_start", "09:30"))
        end_min   = _time_to_minutes(params.get("window_end", "13:30"))
        max_prev  = params.get("max_prev_candle_range", None)
        enable_long  = bool(params.get("enable_long", True))
        enable_short = bool(params.get("enable_short", True))
        flat_time_str: Optional[str] = params.get("flat_time", None)
        hit_priority = params.get("hit_priority", "sl_first")
        flat_min = _time_to_minutes(flat_time_str) if flat_time_str else None

        symbol = df["symbol"].iloc[0] if "symbol" in df.columns else "SYMB"

        # Estado
        in_pos = False
        side: Optional[str] = None
        entry_price: Optional[float] = None
        entry_time: Optional[pd.Timestamp] = None
        waiting_long_reentry = False
        waiting_short_reentry = False

        for i in range(1, len(df)):
            prev = df.iloc[i-1]
            row  = df.iloc[i]

            # Saltar si no hay EMAs aún
            if pd.isna(prev["ema_fast"]) or pd.isna(prev["ema_slow"]) or pd.isna(row["ema_fast"]) or pd.isna(row["ema_slow"]):
                continue

            # ¿Cierro por hora fija?
            if in_pos and flat_min is not None:
                m = row["datetime"].hour * 60 + row["datetime"].minute
                if m >= flat_min:
                    # Cierro a precio de cierre de la vela actual
                    exit_price = float(row["close"])
                    pnl = (exit_price - entry_price) if side == "LONG" else (entry_price - exit_price)
                    trades.append({
                        "timestamp_entry": entry_time.isoformat(),
                        "timestamp_exit": row["datetime"].isoformat(),
                        "symbol": symbol,
                        "side": side,
                        "qty": 1,
                        "entry_price": entry_price,
                        "exit_price": exit_price,
                        "pnl": float(pnl),
                        "strategy": EmaReentryStrategy.name
                    })
                    in_pos = False
                    side = None
                    entry_price = None
                    entry_time = None
                    # seguimos a la próxima vela
                    continue

            # Gestión de salida por TP/SL cuando estoy adentro
            if in_pos:
                hi = float(row["high"])
                lo = float(row["low"])
                if side == "LONG":
                    tp_level = entry_price + tp
                    sl_level = entry_price - sl

                    hit_tp = hi >= tp_level
                    hit_sl = lo <= sl_level

                    if hit_tp and hit_sl:
                        # ambos dentro de la misma vela
                        exit_price = sl_level if hit_priority == "sl_first" else tp_level
                    elif hit_sl:
                        exit_price = sl_level
                    elif hit_tp:
                        exit_price = tp_level
                    else:
                        # no salió todavía
                        continue

                    pnl = exit_price - entry_price

                else:  # SHORT
                    tp_level = entry_price - tp
                    sl_level = entry_price + sl

                    hit_tp = lo <= tp_level
                    hit_sl = hi >= sl_level

                    if hit_tp and hit_sl:
                        exit_price = sl_level if hit_priority == "sl_first" else tp_level
                    elif hit_sl:
                        exit_price = sl_level
                    elif hit_tp:
                        exit_price = tp_level
                    else:
                        continue

                    pnl = entry_price - exit_price

                trades.append({
                    "timestamp_entry": entry_time.isoformat(),
                    "timestamp_exit": row["datetime"].isoformat(),
                    "symbol": symbol,
                    "side": side,
                    "qty": 1,
                    "entry_price": float(entry_price),
                    "exit_price": float(exit_price),
                    "pnl": float(pnl),
                    "strategy": EmaReentryStrategy.name
                })
                in_pos = False
                side = None
                entry_price = None
                entry_time = None
                # sigo a la próxima vela
                continue

            # Si no estoy en posición, veo si puedo armar setup/entrada
            if not _allowed_time(row["datetime"], start_min, end_min):
                # fuera de ventana de entrada (pero sí permitimos salidas más tarde)
                waiting_long_reentry = False
                waiting_short_reentry = False
                continue

            if max_prev is not None and pd.notna(row["prev_range"]):
                if float(row["prev_range"]) >= float(max_prev):
                    # filtro de rango previo incumplido
                    waiting_long_reentry = False
                    waiting_short_reentry = False
                    continue

            # Lógica LONG: tendencia alcista, "caída" bajo EMA50 pero sobre EMA200 y reingreso cerrando sobre EMA50
            if enable_long:
                # setup: veníamos arriba de ambas, y ahora cerró < EMA50 pero > EMA200
                cond_baseline = (prev["close"] > prev["ema_fast"]) and (prev["close"] > prev["ema_slow"])
                cond_pullback = (row["close"] < row["ema_fast"]) and (row["close"] > row["ema_slow"])
                if cond_baseline and cond_pullback:
                    waiting_long_reentry = True

                # entrada: cerrar nuevamente > EMA50, con setup activo
                if waiting_long_reentry and (row["close"] > row["ema_fast"]):
                    in_pos = True
                    side = "LONG"
                    entry_price = float(row["close"])
                    entry_time = row["datetime"]
                    waiting_long_reentry = False
                    continue

            # Lógica SHORT: inverso
            if enable_short:
                cond_baseline_s = (prev["close"] < prev["ema_fast"]) and (prev["close"] < prev["ema_slow"])
                cond_pullback_s = (row["close"] > row["ema_fast"]) and (row["close"] < row["ema_slow"])
                if cond_baseline_s and cond_pullback_s:
                    waiting_short_reentry = True

                if waiting_short_reentry and (row["close"] < row["ema_fast"]):
                    in_pos = True
                    side = "SHORT"
                    entry_price = float(row["close"])
                    entry_time = row["datetime"]
                    waiting_short_reentry = False
                    continue

        # Si quedó abierta al final sin flat_time y sin tocar TP/SL, la cierro a mercado al último close
        if in_pos:
            last = df.iloc[-1]
            exit_price = float(last["close"])
            pnl = (exit_price - entry_price) if side == "LONG" else (entry_price - exit_price)
            trades.append({
                "timestamp_entry": entry_time.isoformat(),
                "timestamp_exit": last["datetime"].isoformat(),
                "symbol": symbol,
                "side": side,
                "qty": 1,
                "entry_price": float(entry_price),
                "exit_price": float(exit_price),
                "pnl": float(pnl),
                "strategy": EmaReentryStrategy.name
            })

        return trades
