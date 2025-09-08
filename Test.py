# TopstepX 15m EMA-50/EMA-200 for two contracts (paste-ready)
# - Auth via /api/Auth/loginKey
# - Bars via /api/History/retrieveBars (requires 'limit')
# - EMAs computed with alpha=2/(n+1), adjust=True (ProjectX-style)

import requests
import pandas as pd
from datetime import datetime, timedelta, timezone

# ==== CONFIG ====
BASE = "https://api.topstepx.com"  # TopstepX production API base
USER = "nicomanzur"
API_KEY = "cgeJyGz6/tEp8Iak42XFEI18Hn1mZOIU4lJRwSUpnXY="

CONTRACT_IDS = [
    "CON.F.US.MNQ.U25",
    "CON.F.US.EP.U25",
]

LIVE = False          # False for sim/eval; True only if you have live entitlement
TF_UNIT = 2           # 2 = Minute
TF_NUM = 15           # 15-minute bars
LOOKBACK_DAYS = 30    # ~2,880 bars at 15m; plenty for EMA-200 warmup

# ==== HELPERS ====
def to_iso_z(dt: datetime) -> str:
    """UTC RFC3339 without microseconds, e.g., 2025-09-05T15:53:54Z."""
    return dt.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")

def http_post(url: str, json_body: dict, headers: dict, timeout: int = 60) -> dict:
    """POST helper with clear server error output."""
    r = requests.post(url, json=json_body, headers=headers, timeout=timeout)
    if r.status_code >= 400:
        # Try to show structured error details from server
        try:
            print("Server error payload:", r.json())
        except Exception:
            print("Server error text:", r.text)
        r.raise_for_status()
    try:
        return r.json()
    except ValueError as e:
        raise RuntimeError(f"Non-JSON response from {url}: {r.text[:500]}") from e

def auth_login_key(user: str, api_key: str) -> str:
    """Authenticate and return JWT token."""
    j = http_post(
        f"{BASE}/api/Auth/loginKey",
        {"userName": user, "apiKey": api_key},
        {"Content-Type": "application/json"},
        timeout=30,
    )
    token = j.get("token")
    if not token:
        raise RuntimeError(f"Auth failed, response was: {j}")
    return token

def retrieve_15m_bars(contract_id: str, token: str, start: datetime, end: datetime) -> pd.DataFrame:
    """Retrieve 15-minute bars (no partial bar) for a contract and return as DataFrame."""
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    # Compute an appropriate limit and cap at 20,000 (endpoint maximum)
    total_minutes = max(0, int((end - start).total_seconds() // 60))
    est_bars = (total_minutes + TF_NUM - 1) // TF_NUM  # ceil
    limit = min(max(est_bars, 1), 20000)

    payload = {
        "contractId": contract_id,
        "live": LIVE,
        "startTime": to_iso_z(start),
        "endTime": to_iso_z(end),
        "unit": TF_UNIT,                 # 2 = Minute
        "unitNumber": TF_NUM,            # 15-minute
        "limit": limit,                  # REQUIRED by API
        "includePartialBar": False       # ignore still-forming bar
    }

    j = http_post(f"{BASE}/api/History/retrieveBars", payload, headers, timeout=60)
    bars = j.get("bars") or []
    if not bars:
        return pd.DataFrame(columns=["t", "o", "h", "l", "c", "v"])

    df = pd.DataFrame(bars)
    # Expect keys: t (timestamp), o,h,l,c (prices), v (volume)
    if "t" not in df or "c" not in df:
        raise RuntimeError(f"Unexpected bar schema: columns={list(df.columns)}; sample={bars[:2]}")
    df["t"] = pd.to_datetime(df["t"], utc=True)
    return df.sort_values("t").reset_index(drop=True)

def ema(series: pd.Series, period: int, projectx_style: bool = True) -> pd.Series:
    """EMA using alpha=2/(n+1). projectx_style=True uses normalized EWM (adjust=True)."""
    alpha = 2.0 / (period + 1.0)
    return series.ewm(alpha=alpha, adjust=True).mean() if projectx_style \
           else series.ewm(span=period, adjust=False).mean()

# ==== MAIN ====
def main():
    token = auth_login_key(USER, API_KEY)

    # Time window (UTC). Avoid including the partial current bar by letting API exclude it.
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=LOOKBACK_DAYS)

    for cid in CONTRACT_IDS:
        print(f"\nPulling 15m bars for {cid} ({to_iso_z(start)} to {to_iso_z(end)})...")
        df = retrieve_15m_bars(cid, token, start, end)
        if df.empty:
            print(f"{cid}: no bars returned.")
            continue

        # Compute EMAs (ProjectX-style)
        df["ema50"] = ema(df["c"], 50, projectx_style=True)
        df["ema200"] = ema(df["c"], 200, projectx_style=True)

        last = df.iloc[-1]
        print(
            f"{cid} @ {last['t']:%Y-%m-%d %H:%M Z}  "
            f"Close={float(last['c']):.2f}  EMA50={float(last['ema50']):.2f}  EMA200={float(last['ema200']):.2f}"
        )

        # Optional: save to CSV next to the script
        out_name = f"{cid.replace('.', '_')}_15m_ema.csv"
        df[["t", "o", "h", "l", "c", "v", "ema50", "ema200"]].to_csv(out_name, index=False)
        print(f"Saved: {out_name}")

if __name__ == "__main__":
    main()
