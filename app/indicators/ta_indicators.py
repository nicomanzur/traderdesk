# app/indicators/ta_indicators.py
from __future__ import annotations

from typing import Sequence, Tuple, Optional, Iterable
import numpy as np
import pandas as pd

# Intentar TA-Lib (preferido)
try:
    import talib as ta
    HAVE_TALIB = True
except Exception:
    HAVE_TALIB = False
    # No levantamos excepción: tendremos fallbacks con pandas/numpy.


# ----------------------
# Helpers de conversión
# ----------------------
def _to_series(x: Iterable) -> pd.Series:
    if isinstance(x, pd.Series):
        return pd.Series(x, dtype="float64")
    return pd.Series(list(map(float, x)), dtype="float64")

def _to_np(x: Iterable) -> np.ndarray:
    if isinstance(x, pd.Series):
        return x.to_numpy(dtype="float64")
    return np.asarray(list(map(float, x)), dtype="float64")

def _series_like(idx, arr: np.ndarray) -> pd.Series:
    s = pd.Series(arr, dtype="float64")
    s.index = idx
    return s


# -------------
# Indicadores
# -------------
def ema_series(series: Sequence[float], period: int) -> pd.Series:
    """
    EMA estilo TA (α=2/(n+1)), primeras period-1 = NaN (seed SMA implícito).
    """
    s = _to_series(series)
    if HAVE_TALIB:
        out = ta.EMA(_to_np(s), timeperiod=period)
        return _series_like(s.index, out)
    # fallback pandas
    return s.ewm(span=period, adjust=False, min_periods=period).mean()

def sma_series(series: Sequence[float], period: int) -> pd.Series:
    s = _to_series(series)
    if HAVE_TALIB:
        out = ta.SMA(_to_np(s), timeperiod=period)
        return _series_like(s.index, out)
    return s.rolling(period, min_periods=1).mean()

def rsi_series(series: Sequence[float], period: int = 14) -> pd.Series:
    s = _to_series(series)
    if HAVE_TALIB:
        out = ta.RSI(_to_np(s), timeperiod=period)
        return _series_like(s.index, out)
    # fallback: RSI simple
    delta = s.diff()
    up = delta.clip(lower=0.0)
    down = (-delta).clip(lower=0.0)
    roll_up = up.ewm(alpha=1/period, adjust=False).mean()
    roll_down = down.ewm(alpha=1/period, adjust=False).mean()
    rs = roll_up / roll_down.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))
    return rsi

def atr_series(high: Sequence[float], low: Sequence[float], close: Sequence[float], period: int = 14) -> pd.Series:
    h, l, c = _to_series(high), _to_series(low), _to_series(close)
    if HAVE_TALIB:
        out = ta.ATR(_to_np(h), _to_np(l), _to_np(c), timeperiod=period)
        return _series_like(h.index, out)
    tr = pd.concat([
        (h - l).abs(),
        (h - c.shift(1)).abs(),
        (l - c.shift(1)).abs()
    ], axis=1).max(axis=1)
    return tr.ewm(alpha=1/period, adjust=False).mean()

def macd_series(close: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9) -> Tuple[pd.Series, pd.Series, pd.Series]:
    c = _to_series(close)
    if HAVE_TALIB:
        macd, macd_signal, macd_hist = ta.MACD(_to_np(c), fastperiod=fast, slowperiod=slow, signalperiod=signal)
        return (_series_like(c.index, macd),
                _series_like(c.index, macd_signal),
                _series_like(c.index, macd_hist))
    # fallback
    ema_fast = c.ewm(span=fast, adjust=False).mean()
    ema_slow = c.ewm(span=slow, adjust=False).mean()
    macd = ema_fast - ema_slow
    macd_signal = macd.ewm(span=signal, adjust=False).mean()
    macd_hist = macd - macd_signal
    return macd, macd_signal, macd_hist

def stoch_kd(high: Sequence[float], low: Sequence[float], close: Sequence[float],
             k: int = 14, d: int = 3, smooth_k: int = 3) -> Tuple[pd.Series, pd.Series]:
    h, l, c = _to_series(high), _to_series(low), _to_series(close)
    if HAVE_TALIB:
        k_arr, d_arr = ta.STOCH(_to_np(h), _to_np(l), _to_np(c),
                                fastk_period=k, slowk_period=smooth_k, slowk_matype=0,
                                slowd_period=d, slowd_matype=0)
        return _series_like(h.index, k_arr), _series_like(h.index, d_arr)
    # fallback
    ll = l.rolling(k, min_periods=1).min()
    hh = h.rolling(k, min_periods=1).max()
    k_raw = (c - ll) / (hh - ll).replace(0, np.nan) * 100.0
    k_smooth = k_raw.rolling(smooth_k, min_periods=1).mean()
    d_line = k_smooth.rolling(d, min_periods=1).mean()
    return k_smooth, d_line

def adx_series(high: Sequence[float], low: Sequence[float], close: Sequence[float], period: int = 14) -> pd.Series:
    h, l, c = _to_series(high), _to_series(low), _to_series(close)
    if HAVE_TALIB:
        out = ta.ADX(_to_np(h), _to_np(l), _to_np(c), timeperiod=period)
        return _series_like(h.index, out)
    # fallback simple (no exactamente igual que TA-Lib)
    tr = pd.concat([
        (h - l).abs(),
        (h - c.shift(1)).abs(),
        (l - c.shift(1)).abs()
    ], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1/period, adjust=False).mean()
    up_move = h.diff()
    down_move = -l.diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)
    plus_di = (pd.Series(plus_dm, index=h.index).ewm(alpha=1/period, adjust=False).mean() / atr) * 100
    minus_di = (pd.Series(minus_dm, index=h.index).ewm(alpha=1/period, adjust=False).mean() / atr) * 100
    dx = ( (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan) ) * 100
    adx = dx.ewm(alpha=1/period, adjust=False).mean()
    return adx
