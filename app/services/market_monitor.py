# app/services/market_monitor.py
from __future__ import annotations

import os
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

import pandas as pd
from zoneinfo import ZoneInfo

from app.brokers.projectx_api import ProjectXClient

# ==============================
# Config por ENV (con defaults)
# ==============================
BAR_MINUTES: int = int(os.getenv("BAR_MINUTES", "15"))
REQUIRED_BARS: int = int(os.getenv("REQUIRED_BARS", "205"))   # EMA200 + margen
WARMUP_BARS: int = int(os.getenv("WARMUP_BARS", "1000"))      # semilla robusta
DEFAULT_LOOKBACK_DAYS: int = int(os.getenv("BARS_LOOKBACK_DAYS", "14"))
FORCE_LIVE: bool = os.getenv("FORCE_LIVE", "").lower() in ("1", "true", "yes")

# Sesión
CHART_SESSION: str = os.getenv("CHART_SESSION", "ETH").upper()   # ETH o RTH
RTH_START: str = os.getenv("RTH_START", "09:30")
RTH_END: str   = os.getenv("RTH_END", "16:00")
NY = ZoneInfo("America/New_York")

# Vela parcial para la semilla (histórico)
INCLUDE_PARTIAL_SEED: bool = os.getenv("INCLUDE_PARTIAL_BARS", "false").lower() in ("1", "true", "yes")

# Contract IDs por ENV
ENV_CONTRACT_MNQ = (
    os.getenv("CONTRACT_ID_MNQ", "").strip()
    or os.getenv("CONTRACT_ID_NQ", "").strip()   # compat.
)
ENV_CONTRACT_ES = os.getenv("CONTRACT_ID_ES", "").strip()

SYNONYMS: Dict[str, List[str]] = {
    "MNQ": ["MNQ", "MICRO NASDAQ", "MICRO E-MINI NASDAQ", "NQ", "E-MINI NASDAQ"],
    "ES":  ["ES", "E-mini S&P", "S&P 500", "E-MINI S&P"],
}

# ==============================
# Snap de estado para la GUI
# ==============================
@dataclass
class Snapshot:
    symbol: str
    contract_id: str
    as_of: str         # ISO UTC (última vela cerrada conocida)
    close: float
    ema50: float
    ema200: float
    color: str         # "green" | "yellow" | "red" | "gray"
    signal: Optional[str]  # "LONG" | "SHORT" | None
    bars: int          # cantidad de barras acumuladas en el estado
    message: str = ""  # texto auxiliar (p.ej. "ok")

    @property
    def label(self) -> str:
        return f"{self.symbol} · {self.contract_id}" if self.contract_id else self.symbol


# ==============================
# Utiles
# ==============================
def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _needed_days(required_bars: int = REQUIRED_BARS,
                 bar_minutes: int = BAR_MINUTES,
                 buffer_days: int = 4) -> int:
    days = math.ceil(required_bars * bar_minutes / (24 * 60))
    return max(days + buffer_days, 7)


def _in_rth(ts_utc: pd.Timestamp) -> bool:
    if CHART_SESSION != "RTH":
        return True
    ts_ny = ts_utc.tz_convert(NY)
    hm = f"{ts_ny.hour:02d}:{ts_ny.minute:02d}"
    return (RTH_START <= hm <= RTH_END)


def _bars_to_df(bars: List[Dict]) -> pd.DataFrame:
    if not bars:
        return pd.DataFrame()
    df = pd.DataFrame(bars).rename(columns={
        "t": "datetime", "o": "open", "h": "high", "l": "low", "c": "close", "v": "volume"
    })
    df["datetime"] = pd.to_datetime(df["datetime"], utc=True)
    return df.sort_values("datetime").reset_index(drop=True)


# EMA util: intentamos usar tu indicador unificado si existe
try:
    from app.indicators.ema import ema as ema_ind  # respeta EMA_MODE del .env
except Exception:
    def ema_ind(series: pd.Series, n: int, mode: str | None = None) -> pd.Series:
        # fallback a pandas (como tenías)
        return pd.Series(series, dtype="float64").ewm(span=n, adjust=False, min_periods=n).mean()


def _color_from_zone(prev_close: float, prev_e50: float, prev_e200: float,
                     curr_close: float, curr_e50: float, curr_e200: float) -> str:
    low_prev, high_prev = (min(prev_e50, prev_e200), max(prev_e50, prev_e200))
    low_curr, high_curr = (min(curr_e50, curr_e200), max(curr_e50, curr_e200))
    prev_in = (low_prev <= prev_close <= high_prev)
    curr_in = (low_curr <= curr_close <= high_curr)
    if prev_in:
        return "green"
    if (not prev_in) and curr_in:
        return "yellow"
    return "red"


def _signal_from_prev_curr(prev_close: float, prev_e50: float, prev_e200: float,
                           curr_close: float, curr_e50: float, curr_e200: float) -> Optional[str]:
    # LONG
    baseline = (prev_close > prev_e50) and (prev_close > prev_e200)
    prev_pb  = (prev_close < prev_e50) and (prev_close > prev_e200)
    reentry  = (curr_close > curr_e50) and (curr_close > curr_e200)
    if baseline and prev_pb and reentry:
        return "LONG"
    # SHORT
    baseline_s = (prev_close < prev_e50) and (prev_close < prev_e200)
    prev_pb_s  = (prev_close > prev_e50) and (prev_close < prev_e200)
    reentry_s  = (curr_close < curr_e50) and (curr_close < curr_e200)
    if baseline_s and prev_pb_s and reentry_s:
        return "SHORT"
    return None


# ==============================
# Monitor de mercado (INCREMENTAL)
# ==============================
class MarketMonitor:
    """
    Modo incremental:
      - Seed con histórico (>=205 velas) -> fija EMA50/EMA200 y prev/curr.
      - Luego consulta SOLO la última vela cerrada; si hay nueva, avanza EMA con α=2/(n+1).
      - Mantiene prev/curr para color y señal sin recalcular todo el DF.
    """

    def __init__(self, symbol_or_contract: str) -> None:
        self.sym_raw = symbol_or_contract.strip().upper()
        self.px = ProjectXClient()
        if not self.px._token:
            self.px.login_with_key()

        # Resolver contractId
        self.contract_id: Optional[str] = self._resolve_contract_id(self.sym_raw)

        # Estado incremental
        self.state = {
            "seeded": False,
            "bars": 0,                 # barras en el dataset que respalda las EMAs
            # prev bar:
            "prev_ts": None,
            "prev_close": None,
            "prev_e50": None,
            "prev_e200": None,
            # curr bar (última cerrada conocida):
            "curr_ts": None,
            "curr_close": None,
            "curr_e50": None,
            "curr_e200": None,
        }

        # Coeficientes de EMA
        self.alpha50  = 2.0 / (50.0 + 1.0)
        self.alpha200 = 2.0 / (200.0 + 1.0)

    # -------- Resolver contrato ----------
    def _resolve_contract_id(self, sym: str) -> Optional[str]:
        # Si ya viene como contractId
        if sym.startswith("CON."):
            return sym

        # Mapear por ENV directo si es MNQ o ES
        if sym in ("MNQ", "NQ") and ENV_CONTRACT_MNQ:
            return ENV_CONTRACT_MNQ
        if sym in ("ES", "SP", "SP500") and ENV_CONTRACT_ES:
            return ENV_CONTRACT_ES

        # Buscar por texto si no hay env (probamos sinónimos)
        texts = SYNONYMS.get(sym, [sym])
        live_flag = True if FORCE_LIVE else False

        for t in texts:
            try:
                contracts = self.px.search_contracts(t, live=live_flag)
                if not contracts:
                    continue
                # activo (front) si hay
                active = [c for c in contracts if c.get("activeContract")] or contracts
                cand = active[0]
                if cand and cand.get("id"):
                    return cand["id"]
            except Exception:
                continue

        return None

    # -------- Seed: histórico suficiente ----------
    def _seed_from_history(self, contract_id: str) -> Tuple[bool, str]:
        lookback_days = int(os.getenv("BARS_LOOKBACK_DAYS", str(DEFAULT_LOOKBACK_DAYS)) or DEFAULT_LOOKBACK_DAYS)
        limit = max(WARMUP_BARS, REQUIRED_BARS + 200)
        live_flag = True if FORCE_LIVE else False

        bars = self.px.retrieve_bars(
            contract_id=contract_id,
            live=live_flag,
            unit=2,
            unit_number=BAR_MINUTES,
            include_partial=INCLUDE_PARTIAL_SEED,
            limit=limit,
            lookback_days=max(lookback_days, _needed_days()),
        )
        df = _bars_to_df(bars)

        # Filtrar RTH si corresponde
        if CHART_SESSION == "RTH" and not df.empty:
            local = df["datetime"].dt.tz_convert(NY)
            hm = local.dt.strftime("%H:%M")
            mask = (hm >= RTH_START) & (hm <= RTH_END)
            df = df[mask].reset_index(drop=True)

        n = len(df)
        if n < REQUIRED_BARS:
            return False, f"Datos insuficientes {n}/{REQUIRED_BARS} velas {BAR_MINUTES}m"

        # Calcular EMAs (usar tu util unificado si existe)
        df["ema50"]  = ema_ind(df["close"], 50)
        df["ema200"] = ema_ind(df["close"], 200)
        if pd.isna(df["ema200"].iloc[-1]):
            return False, "EMA200 aún NaN tras semilla (aumentar lookback)"

        # fijar prev/curr
        prev, curr = df.iloc[-2], df.iloc[-1]
        self.state.update({
            "seeded": True,
            "bars": n,
            "prev_ts": prev["datetime"].to_pydatetime(),
            "prev_close": float(prev["close"]),
            "prev_e50": float(prev["ema50"]),
            "prev_e200": float(prev["ema200"]),
            "curr_ts": curr["datetime"].to_pydatetime(),
            "curr_close": float(curr["close"]),
            "curr_e50": float(curr["ema50"]),
            "curr_e200": float(curr["ema200"]),
        })
        return True, "ok"

    # -------- Obtener última vela cerrada ----------
    def _get_last_closed_bar(self, contract_id: str) -> Optional[Tuple[pd.Timestamp, float]]:
        live_flag = True if FORCE_LIVE else False
        bars = self.px.retrieve_bars(
            contract_id=contract_id,
            live=live_flag,
            unit=2,
            unit_number=BAR_MINUTES,
            include_partial=False,   # SOLO cerradas
            limit=2,
            lookback_days=2,
        )
        df = _bars_to_df(bars)
        if df.empty:
            return None
        last = df.iloc[-1]
        ts = pd.to_datetime(last["datetime"], utc=True)
        # si RTH, ignorar barras fuera de sesión
        if not _in_rth(ts):
            return None
        return ts, float(last["close"])

    # -------- Avanzar EMA incremental ----------
    def _advance_incremental(self, ts: pd.Timestamp, close: float) -> None:
        st = self.state
        # Si bar nueva, correr prev -> curr y actualizar curr con fórmula incremental
        if st["curr_ts"] is None or ts > st["curr_ts"]:
            # mover curr a prev
            st["prev_ts"]    = st["curr_ts"]
            st["prev_close"] = st["curr_close"]
            st["prev_e50"]   = st["curr_e50"]
            st["prev_e200"]  = st["curr_e200"]

            # nueva EMA desde curr previa
            prev_e50  = st["prev_e50"]
            prev_e200 = st["prev_e200"]
            if prev_e50 is None or prev_e200 is None:
                # si por alguna razón no hay prev, no avanzamos
                return

            new_e50  = prev_e50  + self.alpha50  * (close - prev_e50)
            new_e200 = prev_e200 + self.alpha200 * (close - prev_e200)

            st["curr_ts"]    = ts
            st["curr_close"] = close
            st["curr_e50"]   = float(new_e50)
            st["curr_e200"]  = float(new_e200)
            st["bars"]       = int(st.get("bars", 0)) + 1

    # -------- API pública ----------
    def get_snapshot(self) -> Tuple[Optional[Snapshot], str]:
        """
        Devuelve (Snapshot|None, mensaje).
        - None si no hay contrato o no se pudo semillar.
        - Si no hay bar nueva, devuelve el último snapshot conocido (curr).
        """
        if not self.contract_id:
            return None, "Sin contractId (revisá .env o permisos de datos)"

        # Seed si falta
        if not self.state["seeded"]:
            ok, msg = self._seed_from_history(self.contract_id)
            if not ok:
                return None, msg

        # Buscar última vela cerrada (puede no haber si estamos fuera de sesión RTH y pediste RTH)
        last = self._get_last_closed_bar(self.contract_id)
        if last is not None:
            ts, close = last
            # si hay gap grande, re-seed (pérdida de conectividad, finde, etc.)
            st = self.state
            if st["curr_ts"] is not None:
                gap_s = (ts - st["curr_ts"]).total_seconds()
                if gap_s > 20 * 60:  # >20 minutos
                    ok, msg = self._seed_from_history(self.contract_id)
                    if not ok:
                        return None, msg
                elif ts > st["curr_ts"]:
                    self._advance_incremental(ts, close)
            else:
                # curr vacío: re-seed por seguridad
                ok, msg = self._seed_from_history(self.contract_id)
                if not ok:
                    return None, msg

        st = self.state
        if st["curr_ts"] is None or st["curr_e200"] is None:
            return None, "Aún sin snapshot actual"

        # Color & señal desde prev/curr
        if None in (st["prev_close"], st["prev_e50"], st["prev_e200"]):
            color = "gray"
            signal = None
        else:
            color  = _color_from_zone(st["prev_close"], st["prev_e50"], st["prev_e200"],
                                      st["curr_close"], st["curr_e50"], st["curr_e200"])
            signal = _signal_from_prev_curr(st["prev_close"], st["prev_e50"], st["prev_e200"],
                                            st["curr_close"], st["curr_e50"], st["curr_e200"])

        snap = Snapshot(
            symbol=self.sym_raw,
            contract_id=self.contract_id,
            as_of=st["curr_ts"].replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z"),
            close=float(st["curr_close"]),
            ema50=float(st["curr_e50"]),
            ema200=float(st["curr_e200"]),
            color=color if color in ("green", "yellow", "red") else "gray",
            signal=signal,
            bars=int(st["bars"]),
            message="ok",
        )
        return snap, "ok"
