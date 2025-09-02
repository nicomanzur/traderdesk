# app/services/market_monitor.py
from __future__ import annotations

import os
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

import pandas as pd

from app.brokers.projectx_api import ProjectXClient


# ==============================
# Config por ENV (con defaults)
# ==============================
BAR_MINUTES: int = int(os.getenv("BAR_MINUTES", "15"))
REQUIRED_BARS: int = int(os.getenv("REQUIRED_BARS", "205"))  # EMA200 + margen
WARMUP_BARS: int = int(os.getenv("WARMUP_BARS", "600"))      # pedimos de más para amortiguar
DEFAULT_LOOKBACK_DAYS: int = int(os.getenv("BARS_LOOKBACK_DAYS", "7"))
FORCE_LIVE: bool = os.getenv("FORCE_LIVE", "").lower() in ("1", "true", "yes")
# Si tenés los contractId en .env, evitás búsquedas:
ENV_CONTRACT_NQ = os.getenv("CONTRACT_ID_NQ", "").strip()
ENV_CONTRACT_ES = os.getenv("CONTRACT_ID_ES", "").strip()

SYNONYMS: Dict[str, List[str]] = {
    "MNQ": ["MNQ", "NQ", "MICRO NASDAQ", "MICRO E-MINI NASDAQ"],
    "ES":  ["ES", "E-mini S&P", "S&P 500", "E-MINI S&P"],
}

# ==============================
# Snap de estado para la GUI
# ==============================
@dataclass
class Snapshot:
    symbol: str
    contract_id: str
    as_of: str         # ISO UTC
    close: float
    ema50: float
    ema200: float
    color: str         # "green" | "yellow" | "red" | "gray"
    signal: Optional[str]  # "LONG" | "SHORT" | None
    bars: int          # cantidad de barras cargadas
    message: str = ""  # texto auxiliar (p.ej. "ok" o advertencias)

    @property
    def label(self) -> str:
        """
        Compatibilidad con la GUI: un texto corto para mostrar.
        """
        return f"{self.symbol} · {self.contract_id}" if self.contract_id else self.symbol
# ==============================
# Utiles
# ==============================
def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _needed_days(required_bars: int = REQUIRED_BARS,
                 bar_minutes: int = BAR_MINUTES,
                 buffer_days: int = 4) -> int:
    """
    Días mínimos aproximados para cubrir REQUIRED_BARS con barras de 'bar_minutes',
    más un colchón por fines de semana / feriados.
    """
    days = math.ceil(required_bars * bar_minutes / (24 * 60))
    return max(days + buffer_days, 7)


def _ema(series: pd.Series, n: int) -> pd.Series:
    # min_periods=n garantiza que hasta no tener n bars no da valor "válido"
    return series.ewm(span=n, adjust=False, min_periods=n).mean()


def _color_from_zone(prev_close: float, prev_e50: float, prev_e200: float,
                     curr_close: float, curr_e50: float, curr_e200: float) -> str:
    """
    Semáforo por "zona" 50–200:
      - green  : la vela ANTERIOR cerró entre EMA50 y EMA200
      - yellow : la anterior NO estuvo en la zona, pero el PRECIO ACTUAL sí está en la zona
      - red    : resto de los casos
      - gray   : usado externamente si faltan datos
    """
    low_prev, high_prev = (min(prev_e50, prev_e200), max(prev_e50, prev_e200))
    low_curr, high_curr = (min(curr_e50, curr_e200), max(curr_e50, curr_e200))

    prev_in = (low_prev <= prev_close <= high_prev)
    curr_in = (low_curr <= curr_close <= high_curr)

    if prev_in:
        return "green"
    if (not prev_in) and curr_in:
        return "yellow"
    return "red"


def _detect_signal_ema_reentry(df: pd.DataFrame) -> Optional[str]:
    """
    Señal simple estilo "EMA re-entry" (idéntica a la que usamos en live_runner):
      LONG  si prev close > ema50 & > ema200, luego curr close > ema50 & > ema200 tras un PB previo
      SHORT simétrico.
    Requiere >= 205 barras.
    """
    if len(df) < 205:
        return None
    d = df.copy()
    d["ema50"] = _ema(d["close"], 50)
    d["ema200"] = _ema(d["close"], 200)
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


# ==============================
# Monitor de mercado
# ==============================
class MarketMonitor:
    """
    Carga barras 15m, calcula EMA50/EMA200 y entrega un Snapshot con:
      - color (según zona 50–200)
      - signal (LONG/SHORT/None) de la estrategia
      - valores (close, ema50, ema200)
      - info de contrato y timestamp
    """

    def __init__(self, symbol_or_contract: str) -> None:
        """
        symbol_or_contract: "MNQ", "ES" o directamente contractId ("CON.F.US.MNQ.U25")
        """
        self.sym_raw = symbol_or_contract.strip().upper()
        self.px = ProjectXClient()
        # Autenticamos una vez
        if not self.px._token:
            self.px.login_with_key()

        # Resolver contractId
        self.contract_id: Optional[str] = self._resolve_contract_id(self.sym_raw)

    # -------- Resolver contrato ----------
    def _resolve_contract_id(self, sym: str) -> Optional[str]:
        # Si ya viene como contractId
        if sym.startswith("CON."):
            return sym

        # Mapear por ENV directo si es NQ/MNQ o ES
        if sym in ("MNQ", "NQ") and ENV_CONTRACT_NQ:
            return ENV_CONTRACT_NQ
        if sym in ("ES", "SP", "SP500") and ENV_CONTRACT_ES:
            return ENV_CONTRACT_ES

        # Buscar por texto si no hay env (probamos sinónimos)
        texts = SYNONYMS.get(sym, [sym])
        # usar practice (live False) salvo FORCED
        live_flag = True if FORCE_LIVE else False

        for t in texts:
            try:
                contracts = self.px.search_contracts(t, live=live_flag)
                if not contracts:
                    continue
                # contract activo (front) si está disponible
                active = [c for c in contracts if c.get("activeContract")] or contracts
                cand = active[0]
                if cand and cand.get("id"):
                    return cand["id"]
            except Exception:
                continue

        return None

    # -------- Cargar barras y DataFrame ----------
    def _fetch_df(self, contract_id: str) -> pd.DataFrame:
        """
        Intenta traer suficiente histórico para EMA200 en 15m.
        Hace un primer intento "inteligente" y si no alcanza, amplía ventana y límite.
        """
        lookback_env = os.getenv("BARS_LOOKBACK_DAYS")
        lookback_days = int(lookback_env) if lookback_env else _needed_days()
        limit = max(WARMUP_BARS, REQUIRED_BARS + 100)
        live_flag = True if FORCE_LIVE else False  # la mayoría de las cuentas tienen histórico no-live

        bars = self.px.retrieve_bars(
            contract_id=contract_id,
            live=live_flag,
            unit=2,
            unit_number=BAR_MINUTES,
            include_partial=True,
            limit=limit,
            lookback_days=lookback_days,
        )

        df = self._bars_to_df(bars)

        if len(df) < REQUIRED_BARS:
            # Segundo intento más agresivo
            bars2 = self.px.retrieve_bars(
                contract_id=contract_id,
                live=live_flag,
                unit=2,
                unit_number=BAR_MINUTES,
                include_partial=True,
                limit=max(limit, 1200),
                lookback_days=max(lookback_days, max(DEFAULT_LOOKBACK_DAYS, 30)),
            )
            df = self._bars_to_df(bars2)

        return df

    @staticmethod
    def _bars_to_df(bars: List[Dict]) -> pd.DataFrame:
        if not bars:
            return pd.DataFrame()
        df = pd.DataFrame(bars).rename(columns={
            "t": "datetime", "o": "open", "h": "high", "l": "low", "c": "close", "v": "volume"
        })
        df["datetime"] = pd.to_datetime(df["datetime"], utc=True)
        return df.sort_values("datetime").reset_index(drop=True)

    # -------- API pública ----------
    def get_snapshot(self) -> Tuple[Optional[Snapshot], str]:
        """
        Devuelve (Snapshot|None, mensaje).
        - None si no hay contrato o no hay suficientes barras.
        """
        if not self.contract_id:
            return None, "Sin contractId (revisá .env o permisos de datos)"

        df = self._fetch_df(self.contract_id)
        n = len(df)
        if n == 0:
            return None, "No se recibieron barras (ver logs / permisos / contractId)"
        if n < REQUIRED_BARS:
            return None, f"Datos insuficientes {n}/{REQUIRED_BARS} velas {BAR_MINUTES}m"

        # Calcular EMAs
        df = df.copy()
        df["ema50"] = _ema(df["close"], 50)
        df["ema200"] = _ema(df["close"], 200)
        prev, curr = df.iloc[-2], df.iloc[-1]

        # Color (zona 50–200)
        color = _color_from_zone(
            prev_close=float(prev["close"]),
            prev_e50=float(prev["ema50"]),
            prev_e200=float(prev["ema200"]),
            curr_close=float(curr["close"]),
            curr_e50=float(curr["ema50"]),
            curr_e200=float(curr["ema200"]),
        )

        # Señal
        signal = _detect_signal_ema_reentry(df)

        snap = Snapshot(
            symbol=self.sym_raw,
            contract_id=self.contract_id,
            as_of=_utcnow_iso(),
            close=float(curr["close"]),
            ema50=float(curr["ema50"]),
            ema200=float(curr["ema200"]),
            color=color if color in ("green", "yellow", "red") else "gray",
            signal=signal,
            bars=n,
            message="ok",
        )
        return snap, "ok"
