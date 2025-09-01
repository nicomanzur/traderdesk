# tools/debug_contract_id.py
from __future__ import annotations
import os, sys, argparse, json
from pathlib import Path
from typing import Any, Dict, List, Tuple

# asegurar imports relativos al repo
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.brokers.projectx_api import ProjectXClient

# intentaremos usar el helper del runner si existe
def _maybe_choose_active_contract(px: ProjectXClient, sym: str, live: bool) -> Tuple[str|None, Dict[str,Any]|None]:
    try:
        from app.trading.live_runner import choose_active_contract  # type: ignore
        cid, tick, cdict = choose_active_contract(px, sym, live)
        return cid, cdict
    except Exception:
        return None, None

SYNONYMS = {
    "NQ": ["NQ", "ENQ", "MNQ"],
    "ES": ["ES", "EP", "MES"],
}

def search_contracts(px: ProjectXClient, query: str, live: bool) -> List[Dict[str,Any]]:
    data = px.search_contracts(query, live=live)
    return data if isinstance(data, list) else data.get("contracts", []) or []

def print_contract_list(title: str, items: List[Dict[str,Any]], limit: int = 10):
    print(f"\n[{title}] count={len(items)}")
    for i, c in enumerate(items[:limit], 1):
        cid = c.get("id")
        sym = c.get("symbolId") or c.get("symbol") or "?"
        name = c.get("name") or c.get("description") or ""
        act = c.get("activeContract")
        tick = c.get("tickSize")
        tval = c.get("tickValue")
        exp  = c.get("expiration") or c.get("expiry") or c.get("maturity") or ""
        print(f"{i:>2}. id={cid} sym={sym} active={act} tickSize={tick} tickValue={tval} exp={exp} name='{name}'")

def resolve_with_synonyms(px: ProjectXClient, sym: str, live: bool) -> Tuple[str|None, Dict[str,Any]|None, List[Dict[str,Any]]]:
    """Devuelve (contract_id, contract_dict, tried_lists) probando helper + sinónimos."""
    # 1) helper del runner
    cid, cdict = _maybe_choose_active_contract(px, sym, live)
    tried = []
    if cid:
        return cid, cdict, tried

    # 2) sinónimos
    for term in SYNONYMS.get(sym.upper(), [sym]):
        lst = search_contracts(px, term, live)
        tried.append({"term": term, "count": len(lst)})
        if lst:
            active = [c for c in lst if c.get("activeContract")] or lst
            c = active[0]
            return c.get("id"), c, tried

    return None, None, tried

def lookup_by_id(px: ProjectXClient, contract_id: str) -> List[Dict[str,Any]]:
    try:
        data = px.search_contracts_by_id(contract_id)
        return data if isinstance(data, list) else data.get("contracts", []) or []
    except Exception as e:
        print(f"[ERR] searchById {contract_id}: {e}")
        return []

def main():
    ap = argparse.ArgumentParser(description="Debug de contractId (ProjectX/TopstepX)")
    ap.add_argument("--symbol", "-s", action="append", help="Símbolo a resolver (repetible). Ej: --symbol NQ --symbol ES")
    ap.add_argument("--live", default=os.getenv("LIVE_SUBSCRIPTION","true"), help="true/false (por defecto toma LIVE_SUBSCRIPTION)")
    ap.add_argument("--limit", type=int, default=6, help="Máximo a mostrar por búsqueda")
    ap.add_argument("--by-id", dest="by_id", help="Buscar un contractId específico (usa Contract/searchById)")
    ap.add_argument("--dump-json", action="store_true", help="Imprime JSON crudo del contrato resuelto")
    args = ap.parse_args()

    live_flag = str(args.live).lower() == "true"
    symbols = args.symbol or ["NQ","ES"]

    print(f"[Debug] base={os.getenv('PROJECTX_API_BASE')} live={live_flag} symbols={symbols}")
    px = ProjectXClient()
    px.login_with_key()

    # 1) lookup por ID si se pide
    if args.by_id:
        items = lookup_by_id(px, args.by_id)
        print_contract_list(f"searchById({args.by_id})", items, limit=args.limit)
        if args.dump_json and items:
            print("\nJSON:", json.dumps(items[0], indent=2, ensure_ascii=False))
        return

    # 2) por símbolo (robusto)
    for sym in symbols:
        print("\n" + "="*60)
        print(f"[{sym}] Resolviendo contractId (helper + sinónimos)")
        cid, cdict, tried = resolve_with_synonyms(px, sym, live_flag)
        if tried:
            detail = " | ".join([f"{t['term']}:{t['count']}" for t in tried])
            print(f"  intentos: {detail}")
        if not cid:
            print(f"  ❌ No se pudo resolver contractId para {sym}")
            continue
        print(f"  ✅ contractId = {cid}")
        if args.dump_json and cdict:
            print("  JSON:", json.dumps(cdict, indent=2, ensure_ascii=False))

        # 3) además, mostrar primeras coincidencias de la búsqueda “directa”
        lst = search_contracts(px, sym, live_flag)
        print_contract_list(f"searchContracts('{sym}')", lst, limit=args.limit)

if __name__ == "__main__":
    main()
