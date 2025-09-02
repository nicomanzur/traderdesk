# tools/test_bars.py
from __future__ import annotations
import sys, pathlib, argparse

# Asegurar que la raíz del repo esté en sys.path
ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.brokers.projectx_api import ProjectXClient

def main():
    ap = argparse.ArgumentParser(description="Prueba de /api/History/retrieveBars")
    ap.add_argument("--contract-id", "-c", default=None, help="ContractId (ej: CON.F.US.MNQ.U25)")
    ap.add_argument("--live", default="false", help="true/false (por defecto false)")
    ap.add_argument("--unit", type=int, default=2, help="Unidad: 2=Minute (default)")
    ap.add_argument("--unit-number", type=int, default=15, help="Tamaño de barra (15=15m)")
    ap.add_argument("--limit", type=int, default=None, help="Cantidad de barras (usa esto o lookback)")
    ap.add_argument("--lookback-days", type=int, default=2, help="Días hacia atrás (rango por fechas)")
    ap.add_argument("--include-partial", default="true", help="true/false (incluir barra parcial)")
    args = ap.parse_args()

    live_flag = str(args.live).lower() == "true"
    inc_partial = str(args.include_partial).lower() == "true"

    # Si no pasaste contract-id, intentá con variables del .env
    cid = args.contract_id or \
          os.getenv("CONTRACT_ID_MNQ") or \
          os.getenv("CONTRACT_ID_ES") or \
          "CON.F.US.MNQ.U25"

    px = ProjectXClient()
    px.login_with_key()

    print(f"Probando retrieve_bars cid={cid} live={live_flag} unit={args.unit} unit_number={args.unit_number}")
    try:
        bars = px.retrieve_bars(
            contract_id=cid,
            live=live_flag,
            unit=args.unit,
            unit_number=args.unit_number,
            limit=args.limit,
            lookback_days=args.lookback_days if args.limit is None else None,
            include_partial=inc_partial,
        )
        print("Total barras:", len(bars))
        if bars:
            print("Primera barra:", bars[0])
            print("Última  barra:", bars[-1])
    except Exception as e:
        print("ERROR:", e)

if __name__ == "__main__":
    import os
    main()
