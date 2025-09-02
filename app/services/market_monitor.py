# app/services/market_monitor.py
from __future__ import annotations
import os
from typing import Dict, List, Tuple, Optional
import pandas as pd

from app.brokers.projectx_api import ProjectXClient
from app.trading.live_runner import choose_active_contract  # ya lo tenés
from app.strategies.ema_engine import compute_snapshot

SYNONYMS = {
    "NQ": ["NQ", "ENQ", "MNQ"],
    "ES": ["ES", "EP", "MES"],
}

def _build_df_from_bars(bars: List[Dict]) -> pd.DataFrame:
    if not bars: return pd.DataFrame()
    df = pd.DataFrame(bars).rename(columns={"t":"datetime","o":"open","h":"high","l":"low","c":"close","v":"volume"})
    df["datetime"] = pd.to_datetime(df["datetime"], utc=True)
    return df.sort_values("datetime").reset_index(drop=True)

class MarketMonitor:
    """Una instancia por índice (NQ/ES). Reutilizable por GUI y por el runner."""
    def __init__(self, symbol: str):
        self.symbol = symbol.upper()
        self.live_flag = os.getenv("LIVE_SUBSCRIPTION","true").lower()=="true"
        self.include_partial = True
        self.min_bars = int(os.getenv("MIN_BARS_15M","205"))
        self.warmup_limit = int(os.getenv("BARS_LIMIT_WARMUP","1200"))
        self.refresh_limit = int(os.getenv("BARS_LIMIT_REFRESH","400"))

        self._px: Optional[ProjectXClient] = None
        self.contract_id: Optional[str] = os.getenv(f"CONTRACT_ID_{self.symbol}") or None
        self._did_warmup = False

    # -------- infra --------
    @property
    def px(self) -> ProjectXClient:
        if not self._px:
            self._px = ProjectXClient()
            self._px.login_with_key()
        return self._px

    def _resolve_contract_id(self) -> str:
        if self.contract_id:
            return self.contract_id

        # 1) helper
        try:
            cid, _tick, _ = choose_active_contract(self.px, self.symbol, self.live_flag)
            if cid:
                self.contract_id = cid
                return cid
        except Exception:
            pass

        # 2) sinónimos con live true/false
        terms = []
        seen = set()
        for t in [self.symbol] + SYNONYMS.get(self.symbol, []):
            t2 = t.upper().strip()
            if t2 and t2 not in seen:
                terms.append(t2); seen.add(t2)

        for lf in (self.live_flag, not self.live_flag):
            for term in terms:
                try:
                    data = self.px.search_contracts(term, live=lf)
                    contracts = data if isinstance(data, list) else data.get("contracts", []) or []
                    if not contracts: 
                        continue
                    active = [c for c in contracts if c.get("activeContract")] or contracts
                    cid = active[0].get("id")
                    if cid:
                        self.contract_id = cid
                        return cid
                except Exception:
                    continue

        # 3) last chance: available
        for lf in (self.live_flag, not self.live_flag):
            try:
                avail = self.px.list_available_contracts(live=lf)
                items = avail if isinstance(avail, list) else avail.get("contracts", []) or []
                cand = [c for c in items if str(c.get("symbolId","")).upper() in terms]
                if cand:
                    act = [c for c in cand if c.get("activeContract")] or cand
                    cid = act[0].get("id")
                    if cid:
                        self.contract_id = cid
                        return cid
            except Exception:
                pass

        raise RuntimeError(f"Sin contractId para {self.symbol}")

    def _fetch_df(self, limit: int) -> pd.DataFrame:
        cid = self._resolve_contract_id()
        bars = self.px.retrieve_bars(
            contract_id=cid,
            live=self.live_flag,
            unit=2, unit_number=15,
            limit=limit,
            include_partial=self.include_partial,
        )
        return _build_df_from_bars(bars)

    # -------- API pública --------
    def get_snapshot(self) -> Tuple[Optional[object], str]:
        """
        Devuelve (Snapshot | None, mensaje). 
        Si None => mensaje explica por qué (ej. datos insuficientes).
        """
        try:
            df = self._fetch_df(self.refresh_limit)
            if (df.empty or len(df) < self.min_bars) and not self._did_warmup:
                # intentá warm-up una vez
                df_w = self._fetch_df(self.warmup_limit)
                if not df_w.empty:
                    df = df_w
                self._did_warmup = True

            if df.empty or len(df) < self.min_bars:
                have = len(df)
                need = self.min_bars
                return None, f"Datos insuficientes ({have}/{need})"

            snap = compute_snapshot(df, self.symbol, self.contract_id or "")
            if not snap:
                return None, "Snapshot no disponible (EMAs)"
            return snap, "OK"
        except Exception as e:
            return None, f"ERR: {e}"
