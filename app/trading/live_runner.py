from __future__ import annotations
import os, time
from typing import Optional, Dict, Tuple, List
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import pandas as pd

from app.brokers.projectx_api import ProjectXClient
NY = ZoneInfo("America/New_York")

def within_entry_window(ts_utc: pd.Timestamp, start="09:30", end="13:30") -> bool:
    ts_ny = ts_utc.tz_convert(NY)
    hm = f"{ts_ny.hour:02d}:{ts_ny.minute:02d}"
    return start <= hm <= end

def ema(series: pd.Series, n: int) -> pd.Series:
    return series.ewm(span=n, adjust=False, min_periods=n).mean()

def detect_signal_ema_reentry(df: pd.DataFrame) -> Optional[str]:
    if len(df) < 205: return None
    df = df.copy()
    df["ema50"]  = ema(df["close"], 50)
    df["ema200"] = ema(df["close"], 200)
    prev, curr = df.iloc[-2], df.iloc[-1]
    if not within_entry_window(curr["datetime"]): return None
    # LONG
    baseline = (prev["close"] > prev["ema50"]) and (prev["close"] > prev["ema200"])
    prev_pb  = (prev["close"] < prev["ema50"]) and (prev["close"] > prev["ema200"])
    reentry  = (curr["close"] > curr["ema50"]) and (curr["close"] > curr["ema200"])
    if baseline and prev_pb and reentry: return "LONG"
    # SHORT
    baseline_s = (prev["close"] < prev["ema50"]) and (prev["close"] < prev["ema200"])
    prev_pb_s  = (prev["close"] > prev["ema50"]) and (prev["close"] < prev["ema200"])
    reentry_s  = (curr["close"] < curr["ema50"]) and (curr["close"] < curr["ema200"])
    if baseline_s and prev_pb_s and reentry_s: return "SHORT"
    return None

def load_15m_bars(px: ProjectXClient, contract_id: str, use_live_for_bars: bool, limit: int = 300) -> pd.DataFrame:
    bars = px.retrieve_bars(
        contract_id,
        live=use_live_for_bars,   # ← usamos el flag nuevo
        unit=2,                   # Minute
        unit_number=15,           # 15m
        limit=limit,
        include_partial=False,
        lookback_days=30,         # ventana para start/end
    )
    if not bars:
        return pd.DataFrame()
    df = pd.DataFrame(bars).rename(columns={"t":"datetime","o":"open","h":"high","l":"low","c":"close","v":"volume"})
    df["datetime"] = pd.to_datetime(df["datetime"], utc=True)
    return df.sort_values("datetime").reset_index(drop=True)

def choose_active_contract(px: ProjectXClient, search_text: str, live: bool) -> Tuple[str, float, Dict]:
    """
    Devuelve (contract_id, tick_size, contract_dict) para el 'front' activo
    según el texto de búsqueda (ej: 'MNQ', 'ES').
    """
    data = px.search_contracts(search_text, live=live)
    if not data:
        raise RuntimeError(f"Sin contratos para '{search_text}'")

    # Si px.search_contracts ya devuelve lista, úsala; si devuelve dict con 'contracts', extraela
    contracts = data if isinstance(data, list) else data.get("contracts", [])
    if not contracts:
        raise RuntimeError(f"Sin contratos para '{search_text}'")

    active = [c for c in contracts if c.get("activeContract")] or contracts
    contract = active[0]
    contract_id = contract["id"]

    # Si no trae tickSize, pide detalles por ID
    tick_size = contract.get("tickSize", None)
    if tick_size is None:
        details = px.search_contracts_by_id(contract_id) or []
        if details:
            contract = details[0]
            tick_size = contract.get("tickSize", None)

    if tick_size is None:
        # fallback típico para equity index futures
        tick_size = 0.25

    return contract_id, float(tick_size), contract

 
def _round_to_tick(price: float, tick: float) -> float:
    return round(round(price / tick) * tick, 10)

def run_live_once():
    px = ProjectXClient()
    px.login_with_key()
    # px.validate_token()  # para sesiones largas (24h) :contentReference[oaicite:7]{index=7}

    # Cuenta
    accounts = px.search_accounts(only_active=True)
    account_id = next((a["id"] for a in accounts if a.get("canTrade")), None)
    if not account_id: raise RuntimeError("No hay cuenta operable (canTrade=true).")

    # Contrato (tickSize/tickValue)
    live = os.getenv("LIVE_SUBSCRIPTION","true").lower()=="true"
    search_text = os.getenv("SYMBOL_SEARCH","MNQ")
    contracts = px.search_contracts(search_text, live=live)
    if not contracts: raise RuntimeError(f"Sin contratos para '{search_text}'")
    # Elegimos contrato activo (front)
    active = [c for c in contracts if c.get("activeContract")] or contracts
    contract = active[0]
    contract_id = contract["id"]
    # Si no viene tickSize acá, consultá available/searchById:
    if "tickSize" not in contract:
        details = px.search_contracts_by_id(contract_id) or []
        if details: contract = details[0]
    tick_size = float(contract.get("tickSize", 0.25))  # MNQ usual 0.25  :contentReference[oaicite:8]{index=8}

    print(f"[LIVE] account_id={account_id} contract_id={contract_id} tickSize={tick_size}")

    # Parámetros
    dry_run   = os.getenv("DRY_RUN","true").lower()=="true"
    qty       = int(os.getenv("ORDER_SIZE","1"))
    tp_pts    = float(os.getenv("TP_POINTS","60"))
    sl_pts    = float(os.getenv("SL_POINTS","30"))

    last_seen_close: Optional[pd.Timestamp] = None

    while True:
        try:
            history_live = False  # <- histórico sin live para evitar 400
            df = load_15m_bars(px, contract_id, use_live_for_bars=history_live, limit=400)
            if df.empty:
                time.sleep(5); continue

            curr_close_time = df["datetime"].iloc[-1]
            if last_seen_close is not None and curr_close_time <= last_seen_close:
                time.sleep(10); continue

            sig = detect_signal_ema_reentry(df)
            print(f"[{datetime.utcnow().isoformat(timespec='seconds')}Z] Close@{curr_close_time} -> {sig}")

            if sig in ("LONG","SHORT"):
                side = 0 if sig=="LONG" else 1  # 0=Bid buy, 1=Ask sell  :contentReference[oaicite:9]{index=9}
                parent_info = f"EMA_REENTRY_{sig}_{int(time.time())}"

                if dry_run:
                    print(f"DRY_RUN: MARKET {sig} x{qty}")
                else:
                    # 1) Entrada market
                    placed = px.place_order(
                        account_id=account_id,
                        contract_id=contract_id,
                        side=side,
                        size=qty,
                        order_type=2,           # Market  :contentReference[oaicite:10]{index=10}
                        customTag=parent_info
                    )
                    parent_id = placed.get("orderId")
                    print(f"ORDER parent (market) id={parent_id}")

                    # 2) Esperar fill (poll de trades unos segundos)
                    start_iso = (datetime.now(timezone.utc)-timedelta(minutes=2)).isoformat()
                    fill_price = None
                    for _ in range(30):  # ~30s
                        trades = px.search_trades(account_id, start_iso)
                        # buscá el último trade de este símbolo (contractId) y tag
                        for tr in trades[::-1]:
                            if tr.get("contractId")==contract_id:
                                fill_price = float(tr.get("price", 0.0))
                                break
                        if fill_price: break
                        time.sleep(1.0)

                    if not fill_price:
                        print("[WARN] No vi fill aún; sigo sin colocar bracket.")
                    else:
                        # 3) Bracket: TP (limit) y SL (stop) enlazados al parent
                        if sig=="LONG":
                            tp_price = _round_to_tick(fill_price + tp_pts, tick_size)
                            sl_price = _round_to_tick(fill_price - sl_pts, tick_size)
                            tp_side, sl_side = 1, 1  # vender para cerrar
                        else:
                            tp_price = _round_to_tick(fill_price - tp_pts, tick_size)
                            sl_price = _round_to_tick(fill_price + sl_pts, tick_size)
                            tp_side, sl_side = 0, 0  # comprar para cerrar

                        # TP Limit
                        res_tp = px.place_order(
                            account_id=account_id,
                            contract_id=contract_id,
                            side=tp_side,
                            size=qty,
                            order_type=1,              # Limit
                            limit_price=tp_price,
                            customTag=f"{parent_info}_TP",
                            linked_order_id=parent_id   # enlazado
                        )
                        print(f"TP placed id={res_tp.get('orderId')} @ {tp_price}")

                        # SL Stop (Market)
                        res_sl = px.place_order(
                            account_id=account_id,
                            contract_id=contract_id,
                            side=sl_side,
                            size=qty,
                            order_type=4,              # Stop
                            stop_price=sl_price,
                            customTag=f"{parent_info}_SL",
                            linked_order_id=parent_id
                        )
                        print(f"SL placed id={res_sl.get('orderId')} @ {sl_price}")

            last_seen_close = curr_close_time
            time.sleep(10)
        except Exception as e:
            print(f"[WARN] {e}")
            time.sleep(10)
            
    """
    Ejecuta la misma estrategia en varios instrumentos en paralelo (loop único),
    con TP/SL específicos por instrumento. Si se da señal en ambos, entra en ambos.
    Si ya hay posición abierta en NQ y aparece señal en ES, entra igual (no bloquea).
    """
# app/trading/live_runner.py

# ... (dejá tus otras funciones/EMA/choose_active_contract/load_15m_bars)

def run_live_multi(stop_event=None, logger=None):
    """
    Igual que antes, pero:
      - acepta stop_event (threading.Event) para detener limpio
      - acepta logger(str)->None para mandar logs a la GUI
    """
    def log(msg: str):
        try:
            if logger:
                logger(str(msg))
            else:
                print(msg)
        except Exception:
            print(msg)

    def should_stop() -> bool:
        return bool(stop_event and stop_event.is_set())

    try:
        px = ProjectXClient()
        px.login_with_key()

        accounts = px.search_accounts(only_active=True)
        account_id = next((a["id"] for a in accounts if a.get("canTrade")), None)
        if not account_id:
            raise RuntimeError("No hay cuenta operable (canTrade=true).")

        raw_symbols = os.getenv("SYMBOLS", "MNQ,ES")
        symbols: List[str] = [s.strip().upper() for s in raw_symbols.split(",") if s.strip()]

        live_flag = os.getenv("LIVE_SUBSCRIPTION", "true").lower() == "true"
        bars_use_live = os.getenv("BARS_USE_LIVE", "false").lower() == "true"

        inst_cfg: Dict[str, Dict] = {}
        for sym in symbols:
            qty = int(os.getenv(f"ORDER_SIZE_{sym}", os.getenv("ORDER_SIZE", "1")))
            tp_pts = float(os.getenv(f"TP_POINTS_{sym}", os.getenv("TP_POINTS", "60")))
            sl_pts = float(os.getenv(f"SL_POINTS_{sym}", os.getenv("SL_POINTS", "30")))
            inst_cfg[sym] = {"search_text": sym, "qty": qty, "tp_pts": tp_pts, "sl_pts": sl_pts}

        by_symbol: Dict[str, Dict] = {}
        for sym, cfg in inst_cfg.items():
            contract_id, tick_size, _c = choose_active_contract(ProjectXClient(), cfg["search_text"], live_flag)
            by_symbol[sym] = {
                "contract_id": contract_id,
                "tick_size": tick_size,
                "qty": cfg["qty"],
                "tp_pts": cfg["tp_pts"],
                "sl_pts": cfg["sl_pts"],
            }
            log(f"[LIVE] {sym}: contract_id={contract_id} tickSize={tick_size} qty={cfg['qty']} TP={cfg['tp_pts']} SL={cfg['sl_pts']}")

        last_seen_close: Dict[str, Optional[pd.Timestamp]] = {sym: None for sym in by_symbol.keys()}
        dry_run = os.getenv("DRY_RUN", "true").lower() == "true"

        while not should_stop():
            for sym, info in by_symbol.items():
                if should_stop():
                    break

                contract_id = info["contract_id"]
                tick_size   = info["tick_size"]
                qty         = info["qty"]
                tp_pts      = info["tp_pts"]
                sl_pts      = info["sl_pts"]

                df = load_15m_bars(ProjectXClient(), contract_id, use_live_for_bars=bars_use_live, limit=400)
                if df.empty:
                    continue

                curr_close_time = df["datetime"].iloc[-1]
                if last_seen_close[sym] is not None and curr_close_time <= last_seen_close[sym]:
                    continue

                sig = detect_signal_ema_reentry(df)
                log(f"[{sym}] [{datetime.utcnow().isoformat(timespec='seconds')}Z] Close@{curr_close_time} -> {sig}")

                if sig in ("LONG","SHORT"):
                    side = 0 if sig == "LONG" else 1
                    parent_info = f"{sym}_EMA_REENTRY_{sig}_{int(time.time())}"

                    if dry_run:
                        log(f"[{sym}] DRY_RUN: MARKET {sig} x{qty}")
                    else:
                        # Entrada market
                        placed = ProjectXClient().place_order(
                            account_id=account_id,
                            contract_id=contract_id,
                            side=side,
                            size=qty,
                            order_type=2,
                            customTag=parent_info
                        )
                        parent_id = placed.get("orderId")
                        log(f"[{sym}] ORDER parent (market) id={parent_id}")

                        # Esperar fill
                        start_iso = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
                        fill_price = None
                        for _ in range(30):
                            if should_stop():
                                break
                            trades = ProjectXClient().search_trades(account_id, start_iso)
                            for tr in trades[::-1]:
                                if tr.get("contractId") == contract_id:
                                    fill_price = float(tr.get("price", 0.0))
                                    break
                            if fill_price:
                                break
                            time.sleep(1.0)

                        if not fill_price:
                            log(f"[{sym}] [WARN] No vi fill aún; sigo sin colocar bracket.")
                        else:
                            def _round_to_tick(price: float, tick: float) -> float:
                                return round(round(price / tick) * tick, 10)

                            if sig == "LONG":
                                tp_price = _round_to_tick(fill_price + tp_pts, tick_size)
                                sl_price = _round_to_tick(fill_price - sl_pts, tick_size)
                                tp_side, sl_side = 1, 1
                            else:
                                tp_price = _round_to_tick(fill_price - tp_pts, tick_size)
                                sl_price = _round_to_tick(fill_price + sl_pts, tick_size)
                                tp_side, sl_side = 0, 0

                            res_tp = ProjectXClient().place_order(
                                account_id=account_id,
                                contract_id=contract_id,
                                side=tp_side,
                                size=qty,
                                order_type=1,
                                limit_price=tp_price,
                                customTag=f"{parent_info}_TP",
                                linked_order_id=parent_id
                            )
                            log(f"[{sym}] TP placed id={res_tp.get('orderId')} @ {tp_price}")

                            res_sl = ProjectXClient().place_order(
                                account_id=account_id,
                                contract_id=contract_id,
                                side=sl_side,
                                size=qty,
                                order_type=4,
                                stop_price=sl_price,
                                customTag=f"{parent_info}_SL",
                                linked_order_id=parent_id
                            )
                            log(f"[{sym}] SL placed id={res_sl.get('orderId')} @ {sl_price}")

                last_seen_close[sym] = curr_close_time

            # sleep cooperativo
            for _ in range(10):
                if should_stop():
                    break
                time.sleep(1)

    except Exception as e:
        log(f"[MULTI][ERR] {e}")


    # --- Inicialización cliente y auth ---
    px = ProjectXClient()
    px.login_with_key()

    # --- Cuenta operable ---
    accounts = px.search_accounts(only_active=True)
    account_id = next((a["id"] for a in accounts if a.get("canTrade")), None)
    if not account_id:
        raise RuntimeError("No hay cuenta operable (canTrade=true).")

    # --- Lista de símbolos a operar (desde .env) ---
    raw_symbols = os.getenv("SYMBOLS", "MNQ,ES")
    symbols: List[str] = [s.strip() for s in raw_symbols.split(",") if s.strip()]

    live_flag = os.getenv("LIVE_SUBSCRIPTION", "true").lower() == "true"
    bars_use_live = os.getenv("BARS_USE_LIVE", "false").lower() == "true"

    # --- Parametría por instrumento (TP/SL/size) ---
    def _get_i(name: str, default: int) -> int:
        v = os.getenv(name, "").strip()
        return int(v) if v else default

    def _get_f(name: str, default: float) -> float:
        v = os.getenv(name, "").strip()
        return float(v) if v else default

    # Construimos la configuración por instrumento
    inst_cfg: Dict[str, Dict] = {}
    for sym in symbols:
        upper = sym.upper()
        # Tamaño (ORDER_SIZE_SYM o fallback ORDER_SIZE global o 1)
        size = os.getenv(f"ORDER_SIZE_{upper}", os.getenv("ORDER_SIZE", "1"))
        qty = int(size)

        # TP/SL específicos (o globales)
        tp = os.getenv(f"TP_POINTS_{upper}", os.getenv("TP_POINTS", "60"))
        sl = os.getenv(f"SL_POINTS_{upper}", os.getenv("SL_POINTS", "30"))
        tp_pts = float(tp)
        sl_pts = float(sl)

        inst_cfg[upper] = {
            "search_text": upper,   # lo usamos para buscar contrato
            "qty": qty,
            "tp_pts": tp_pts,
            "sl_pts": sl_pts,
        }

    # --- Resolver contratos y tick sizes por instrumento ---
    by_symbol: Dict[str, Dict] = {}
    for sym, cfg in inst_cfg.items():
        contract_id, tick_size, contract = choose_active_contract(px, cfg["search_text"], live_flag)
        by_symbol[sym] = {
            "contract_id": contract_id,
            "tick_size": tick_size,
            "qty": cfg["qty"],
            "tp_pts": cfg["tp_pts"],
            "sl_pts": cfg["sl_pts"],
        }
        print(f"[LIVE] {sym}: contract_id={contract_id} tickSize={tick_size} qty={cfg['qty']} TP={cfg['tp_pts']} SL={cfg['sl_pts']}")

    # --- Estado por instrumento ---
    last_seen_close: Dict[str, Optional[pd.Timestamp]] = {sym: None for sym in by_symbol.keys()}

    # --- Loop principal ---
    while True:
        try:
            for sym, info in by_symbol.items():
                contract_id = info["contract_id"]
                tick_size   = info["tick_size"]
                qty         = info["qty"]
                tp_pts      = info["tp_pts"]
                sl_pts      = info["sl_pts"]

                df = load_15m_bars(px, contract_id, use_live_for_bars=bars_use_live, limit=400)
                if df.empty:
                    continue

                curr_close_time = df["datetime"].iloc[-1]
                if last_seen_close[sym] is not None and curr_close_time <= last_seen_close[sym]:
                    continue

                sig = detect_signal_ema_reentry(df)
                print(f"[{sym}] [{datetime.utcnow().isoformat(timespec='seconds')}Z] Close@{curr_close_time} -> {sig}")

                if sig in ("LONG","SHORT"):
                    side = 0 if sig == "LONG" else 1
                    parent_info = f"{sym}_EMA_REENTRY_{sig}_{int(time.time())}"
                    dry_run = os.getenv("DRY_RUN", "true").lower() == "true"

                    if dry_run:
                        print(f"[{sym}] DRY_RUN: MARKET {sig} x{qty}")
                    else:
                        # 1) Entrada market
                        placed = px.place_order(
                            account_id=account_id,
                            contract_id=contract_id,
                            side=side,
                            size=qty,
                            order_type=2,           # Market
                            customTag=parent_info
                        )
                        parent_id = placed.get("orderId")
                        print(f"[{sym}] ORDER parent (market) id={parent_id}")

                        # 2) Esperar fill y obtener precio
                        start_iso = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
                        fill_price = None
                        for _ in range(30):  # ~30s
                            trades = px.search_trades(account_id, start_iso)
                            for tr in trades[::-1]:
                                if tr.get("contractId") == contract_id:
                                    fill_price = float(tr.get("price", 0.0))
                                    break
                            if fill_price:
                                break
                            time.sleep(1.0)

                        if not fill_price:
                            print(f"[{sym}] [WARN] No vi fill aún; sigo sin colocar bracket.")
                        else:
                            # 3) Colocar brackets (TP Limit y SL Stop) enlazados
                            def _round_to_tick(price: float, tick: float) -> float:
                                return round(round(price / tick) * tick, 10)

                            if sig == "LONG":
                                tp_price = _round_to_tick(fill_price + tp_pts, tick_size)
                                sl_price = _round_to_tick(fill_price - sl_pts, tick_size)
                                tp_side, sl_side = 1, 1  # vender para cerrar
                            else:
                                tp_price = _round_to_tick(fill_price - tp_pts, tick_size)
                                sl_price = _round_to_tick(fill_price + sl_pts, tick_size)
                                tp_side, sl_side = 0, 0  # comprar para cerrar

                            # TP Limit
                            res_tp = px.place_order(
                                account_id=account_id,
                                contract_id=contract_id,
                                side=tp_side,
                                size=qty,
                                order_type=1,            # Limit
                                limit_price=tp_price,
                                customTag=f"{parent_info}_TP",
                                linked_order_id=parent_id
                            )
                            print(f"[{sym}] TP placed id={res_tp.get('orderId')} @ {tp_price}")

                            # SL Stop (Market)
                            res_sl = px.place_order(
                                account_id=account_id,
                                contract_id=contract_id,
                                side=sl_side,
                                size=qty,
                                order_type=4,            # Stop
                                stop_price=sl_price,
                                customTag=f"{parent_info}_SL",
                                linked_order_id=parent_id
                            )
                            print(f"[{sym}] SL placed id={res_sl.get('orderId')} @ {sl_price}")

                last_seen_close[sym] = curr_close_time

            # Pequeña pausa general (no abuses el rate limit)
            time.sleep(10)

        except Exception as e:
            print(f"[MULTI][WARN] {e}")
            time.sleep(10)


if __name__ == "__main__":
    run_live_once()