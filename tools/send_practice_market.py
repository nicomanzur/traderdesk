# tools/send_practice_market.py
from __future__ import annotations
import os, time, sys
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Tuple

# asegurar imports relativos al repo
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.brokers.projectx_api import ProjectXClient

def pick_practice_account(px: ProjectXClient, prefer_substr: str = "practice") -> Tuple[int, Dict[str, Any]]:
    """
    Devuelve (account_id, account_dict) de la cuenta 'practice' (por substring en el nombre, case-insensitive)
    con canTrade=True. Si no encuentra, hace fallback a la primera canTrade.
    """
    accounts = px.search_accounts(only_active=True)
    if not isinstance(accounts, list):
        accounts = accounts.get("accounts", [])
    if not accounts:
        raise RuntimeError("No se encontraron cuentas activas")

    prefer_substr = (prefer_substr or "").lower()
    for a in accounts:
        if a.get("canTrade") and prefer_substr in (a.get("name", "").lower()):
            return a["id"], a
    for a in accounts:
        if a.get("canTrade"):
            return a["id"], a
    raise RuntimeError("No hay cuentas con canTrade=true")

def choose_active_contract(px: ProjectXClient, search_text: str, live: bool) -> Tuple[str, Dict[str, Any]]:
    """
    Devuelve (contract_id, contract_dict) del contrato activo (front) para 'search_text' (ej. 'NQ', 'ES').
    """
    data = px.search_contracts(search_text, live=live)
    contracts = data if isinstance(data, list) else data.get("contracts", [])
    if not contracts:
        raise RuntimeError(f"Sin contratos para '{search_text}'")
    active = [c for c in contracts if c.get("activeContract")] or contracts
    c = active[0]
    return c["id"], c

def wait_fill_price(px: ProjectXClient, account_id: int, contract_id: str, window_sec: int = 12) -> float | None:
    start_iso = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
    for _ in range(max(1, window_sec * 2)):  # pasos de 0.5s
        trades = px.search_trades(account_id, start_iso)
        for tr in trades[::-1]:
            if tr.get("contractId") == contract_id:
                try:
                    return float(tr.get("price", 0.0))
                except Exception:
                    return None
        time.sleep(0.5)
    return None

def place_market(px: ProjectXClient, account_id: int, contract_id: str, side: int, size: int, tag: str) -> str:
    try:
        placed = px.place_order(
            account_id=account_id,
            contract_id=contract_id,
            side=side,
            size=size,
            order_type=2,    # Market
            customTag=tag
        )
        return placed.get("orderId", "")
    except Exception as e:
        # imprime el mensaje completo (incluye status/text si 400/403/etc.)
        raise RuntimeError(f"place_market error ({contract_id}): {e}")


def flatten_now(px: ProjectXClient, account_id: int, contract_id: str, last_side: int, size: int, tag: str):
    """
    Cierra inmediatamente con una Market opuesta (para dejar la cuenta flat tras la prueba).
    """
    opposite = 1 - last_side
    px.place_order(
        account_id=account_id,
        contract_id=contract_id,
        side=opposite,
        size=size,
        order_type=2,
        customTag=f"{tag}_FLATTEN"
    )

def main():
    px = ProjectXClient()
    px.login_with_key()

    # guardas de seguridad por env
    dry_run = os.getenv("DRY_RUN", "true").lower() == "true"
    confirm = os.getenv("CONFIRM_SEND", "false").lower() == "true"
    auto_flatten = os.getenv("AUTO_FLATTEN", "true").lower() == "true"
    if dry_run:
        raise SystemExit("DRY_RUN=true -> no se envían órdenes. Poné DRY_RUN=false en .env para probar.")
    if not confirm:
        raise SystemExit("CONFIRM_SEND=false -> seguridad activa. Poné CONFIRM_SEND=true en .env para continuar.")

    # obtener cuenta PRACTICE
    prefer = os.getenv("ACCOUNT_NAME_FILTER", "practice")
    account_id, acc = pick_practice_account(px, prefer_substr=prefer)
    print(f"Cuenta elegida: {acc.get('name')} (id={account_id})")

    live_flag = os.getenv("LIVE_SUBSCRIPTION", "true").lower() == "true"

    # contratos: NQ y ES
    id_nq, c_nq = choose_active_contract(px, "NQ", live_flag)
    id_es, c_es = choose_active_contract(px, "ES", live_flag)
    print(f"NQ -> {id_nq}")
    print(f"ES -> {id_es}")

    # cantidades
    qty_nq = int(os.getenv("ORDER_SIZE_NQ", "1"))
    qty_es = int(os.getenv("ORDER_SIZE_ES", "1"))

    # lado de prueba (0=Buy; 1=Sell). Cambiá si querés short.
    side = 0

    # enviar NQ
    tag_nq = f"TEST_PRACTICE_NQ_{int(time.time())}"
    print(f"\n===> Enviando MARKET NQ x{qty_nq}")
    oid_nq = place_market(px, account_id, id_nq, side, qty_nq, tag_nq)
    print(f"orderId NQ: {oid_nq or '(desconocido)'}")
    fill_nq = wait_fill_price(px, account_id, id_nq, window_sec=12)
    print(f"Fill NQ: {fill_nq if fill_nq is not None else 'no detectado todavía'}")

    # enviar ES
    tag_es = f"TEST_PRACTICE_ES_{int(time.time())}"
    print(f"\n===> Enviando MARKET ES x{qty_es}")
    oid_es = place_market(px, account_id, id_es, side, qty_es, tag_es)
    print(f"orderId ES: {oid_es or '(desconocido)'}")
    fill_es = wait_fill_price(px, account_id, id_es, window_sec=12)
    print(f"Fill ES: {fill_es if fill_es is not None else 'no detectado todavía'}")

    # dejar flat (opcional)
    if auto_flatten:
        print("\n===> Flatten automático")
        try:
            if qty_nq > 0:
                flatten_now(px, account_id, id_nq, last_side=side, size=qty_nq, tag=tag_nq)
                print("Flatten NQ enviado")
            if qty_es > 0:
                flatten_now(px, account_id, id_es, last_side=side, size=qty_es, tag=tag_es)
                print("Flatten ES enviado")
        except Exception as e:
            print(f"⚠️ Flatten falló: {e}")

    print("\n✅ Prueba finalizada. Revisá órdenes/fills en tu panel (Practice).")

if __name__ == "__main__":
    main()
