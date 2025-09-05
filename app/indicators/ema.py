# app/indicators/ema.py
from __future__ import annotations

from typing import Sequence, Optional, Iterable, Tuple
import os

import pandas as pd

# Intentar usar Polars (como el SDK de ProjectX)
_USE_POLARS_DEFAULT = True
try:
    import polars as pl
    HAVE_POLARS = True
except Exception:
    HAVE_POLARS = False


def _to_float_series(series_or_seq: Iterable) -> pd.Series:
    """
    Convierte una serie/secuencia a pandas.Series[float64].
    Acepta: list/tuple/np.array/pd.Series.
    """
    if isinstance(series_or_seq, pd.Series):
        return pd.Series(series_or_seq, dtype="float64")
    return pd.Series(list(map(float, series_or_seq)), dtype="float64")


def _ema_series_projectx(series: Sequence[float], period: int) -> pd.Series:
    """
    ProjectX-style EMA usando Polars ewm_mean(alpha, adjust=True por defecto).

    - alpha = 2/(period+1)
    - adjust=True (normalizado, como el SDK)
    - min_periods por defecto (1)
    - Devuelve pd.Series (float64) del mismo tamaño que la entrada.
    """
    s = _to_float_series(series)
    alpha = 2.0 / (period + 1.0)

    if not HAVE_POLARS:
        # Fallback con pandas pero manteniendo adjust=True para emular el SDK
        return s.ewm(span=period, adjust=True, min_periods=1).mean()

    df = pl.DataFrame({"close": s.to_list()})
    # Polars: ewm_mean(alpha=..., adjust=True por default)
    df2 = df.with_columns(pl.col("close").ewm_mean(alpha=alpha).alias(f"ema_{period}"))
    out = df2.select(f"ema_{period}").to_pandas()[f"ema_{period}"].astype("float64")
    out.index = s.index  # preservar índice original
    return out


def _ema_series_ta(series: Sequence[float], period: int) -> pd.Series:
    """
    TA-style EMA (pandas) con adjust=False y min_periods=period
    (lo que venías usando antes para “clavar” con TradingView/TA-Lib).
    """
    s = _to_float_series(series)
    return s.ewm(span=period, adjust=False, min_periods=period).mean()


def ema(series: Sequence[float], period: int) -> pd.Series:
    """
    EMA como SERIE COMPLETA.
    Por defecto usa estilo ProjectX/SDK (Polars adjust=True).
    Podés forzar estilo con la env EMA_STYLE:
      - EMA_STYLE=projectx  -> Polars adjust=True (o pandas adjust=True si no hay polars)
      - EMA_STYLE=ta        -> pandas adjust=False, min_periods=period
    """
    style = os.getenv("EMA_STYLE", "projectx").lower()
    if style == "ta":
        return _ema_series_ta(series, period)
    # default: projectx
    return _ema_series_projectx(series, period)


def exponential_moving_average(data: Sequence[float], period: int) -> Optional[float]:
    """
    EMA como ÚLTIMO valor (útil para consultas puntuales).
    Respeta EMA_STYLE como ema().
    """
    s = ema(data, period)
    if s.empty or pd.isna(s.iloc[-1]):
        return None
    return float(s.iloc[-1])


# Helpers opcionales si querés llamar explícitamente uno u otro estilo
def ema_projectx(series: Sequence[float], period: int) -> pd.Series:
    return _ema_series_projectx(series, period)


def ema_ta(series: Sequence[float], period: int) -> pd.Series:
    return _ema_series_ta(series, period)
