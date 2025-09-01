import os
import time
import json
from typing import Any, Dict, List, Optional, Tuple
from datetime import datetime, timedelta, timezone
import requests
from dotenv import load_dotenv

DEMO_API = "https://gateway-api-demo.s2f.projectx.com"  # docs
# En prod, tu prop firm te dará la URL base correspondiente.

class ProjectXClient:
    def __init__(self, base_api: Optional[str] = None):
    #1) Cargá .env con override=True (si había variables antiguas en el entorno, las pisa)
        from dotenv import load_dotenv, find_dotenv
        load_dotenv(find_dotenv(usecwd=True), override=True)

        self.user = os.getenv("PROJECTX_USER", "").strip()
        self.api_key = os.getenv("PROJECTX_API_KEY", "").strip()
        env = os.getenv("PROJECTX_ENV", "prod").strip().lower()
        configured_base = os.getenv("PROJECTX_API_BASE", "").strip()

        # 2) Resolución de base_api robusta
        if base_api:
            self.base_api = base_api
        elif configured_base:
            self.base_api = configured_base
        elif env == "demo":
            self.base_api = "https://gateway-api-demo.s2f.projectx.com"
        else:
            raise RuntimeError(
                "PROJECTX_API_BASE no está configurado y el entorno no es 'demo'. "
                "Definí PROJECTX_API_BASE en .env (ej: https://api.topstepx.com)."
            )

        self.session = requests.Session()
        self.token: Optional[str] = None
        self.token_acquired_at: float = 0.0

        # 3) Log de diagnóstico
        print(f"[ProjectXClient] base_api={self.base_api} env={env} user={self.user[:2]}***")
    # ---- Auth ----
    def login_with_key(self) -> str:
        """POST /api/Auth/loginKey -> token (JWT)"""
        url = f"{self.base_api}/api/Auth/loginKey"
        headers = {"Content-Type": "application/json", "accept": "text/plain"}
        payload = {"userName": self.user, "apiKey": self.api_key}
        resp = self.session.post(url, json=payload, headers=headers, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        if not data.get("success"):
            raise RuntimeError(f"Auth failed: success={data.get('success')} "
                               f"errorCode={data.get('errorCode')} "
                               f"errorMessage={data.get('errorMessage')}")
        self.token = data["token"]
        self.token_acquired_at = time.time()
        return self.token

    def validate_token(self) -> str:
        """POST /api/Auth/validate -> newToken (si expira en 24h)"""
        url = f"{self.base_api}/api/Auth/validate"
        resp = self.session.post(url, headers=self._headers(), timeout=15)
        resp.raise_for_status()
        data = resp.json()
        if data.get("newToken"):
            self.token = data["newToken"]
            self.token_acquired_at = time.time()
        return self.token

    def _headers(self) -> Dict[str, str]:
        if not self.token:
            raise RuntimeError("Token no inicializado; llamá login_with_key()")
        return {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json", "accept": "text/plain"}

    # ---- Accounts ----
    def search_accounts(self, only_active: bool = True) -> List[Dict[str, Any]]:
        url = f"{self.base_api}/api/Account/search"
        payload = {"onlyActiveAccounts": bool(only_active)}
        r = self.session.post(url, headers=self._headers(), json=payload, timeout=20)
        r.raise_for_status()
        data = r.json()
        if not data.get("success"):
            raise RuntimeError(f"Account search failed: {data}")
        return data.get("accounts", [])

    # ---- Contracts ----
    def search_contracts(self, search_text: str, live: bool = True) -> List[Dict[str, Any]]:
        url = f"{self.base_api}/api/Contract/search"
        payload = {"live": bool(live), "searchText": search_text}
        r = self.session.post(url, headers=self._headers(), json=payload, timeout=20)
        r.raise_for_status()
        data = r.json()
        if not data.get("success"):
            raise RuntimeError(f"Contract search failed: {data}")
        return data.get("contracts", [])

    def list_available_contracts(self, live: bool = True) -> List[Dict[str, Any]]:
        url = f"{self.base_api}/api/Contract/available"
        payload = {"live": bool(live)}
        r = self.session.post(url, headers=self._headers(), json=payload, timeout=20)
        r.raise_for_status()
        data = r.json()
        if not data.get("success"):
            raise RuntimeError(f"Available contracts failed: {data}")
        return data.get("contracts", [])

    # ---- History (bars) ----
    def retrieve_bars(
    self,
    contract_id: str,
    live: bool,
    unit: int = 2,          # 2 = Minute (según doc)
    unit_number: int = 15,  # 15m
    limit: int = 400,
    include_partial: bool = False,
    lookback_days: int = 30,  # NUEVO: para construir start/end
):
        from datetime import datetime, timedelta, timezone

        url = f"{self.base_api}/api/History/retrieveBars"
        # La doc usa accept: text/plain; mantenemos ese header
        headers = {
        "Authorization": f"Bearer {self.token}",
        "Content-Type": "application/json",
        "accept": "text/plain",
    }

        # Construimos una ventana [startTime, endTime] ISO-UTC como en el ejemplo oficial
        end = datetime.now(timezone.utc).replace(microsecond=0)
        start = end - timedelta(days=lookback_days)
        # Formato "YYYY-MM-DDTHH:MM:SSZ"
        end_iso = end.strftime("%Y-%m-%dT%H:%M:%SZ")
        start_iso = start.strftime("%Y-%m-%dT%H:%M:%SZ")

        payload = {
        "contractId": contract_id,
        "live": bool(live),
        "startTime": start_iso,
        "endTime": end_iso,
        "unit": int(unit),
        "unitNumber": int(unit_number),
        "limit": int(limit),
        "includePartialBar": bool(include_partial),
        }

        r = self.session.post(url, headers=headers, json=payload, timeout=30)
        # Si el server devuelve 400, mostremos el texto para entender el motivo exacto
        if r.status_code >= 400:
            raise RuntimeError(f"retrieveBars {r.status_code}: {r.text}")

        data = r.json()
        if not data.get("success"):
            raise RuntimeError(f"retrieveBars failed: {data}")

        return data.get("bars", [])

        
    # ---- Orders ----
    def place_order(
        self,
        account_id: int,
        contract_id: str,
        side: int,                 # 0=Buy, 1=Sell
        size: int,
        order_type: int,           # 2=Market, 1=Limit, 4=Stop, etc.
        limit_price: float | None = None,
        stop_price: float | None = None,
        trail_price: float | None = None,
        customTag: str | None = None,
        linked_order_id: str | None = None,
    ) -> dict:
        """
        POST /api/Order/place
        """
        url = f"{self.base_api}/api/Order/place"
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            "accept": "text/plain",
        }

        payload = {
            "accountId": int(account_id),
            "contractId": contract_id,
            "type": int(order_type),    # <- la API usa 'type'
            "side": int(side),
            "size": int(size),
            "limitPrice": limit_price,
            "stopPrice": stop_price,
            "trailPrice": trail_price,
            "customTag": customTag,
            "linkedOrderId": linked_order_id,
        }

        r = self.session.post(url, headers=headers, json=payload, timeout=20)
        # Mostrar motivo exacto si hay 4xx/5xx
        if r.status_code >= 400:
            raise RuntimeError(f"order.place {r.status_code}: {r.text}")

        data = r.json()
        if not data.get("success"):
            raise RuntimeError(f"order.place failed: {data}")

        return data


    def cancel_order(self, account_id: int, order_id: int) -> Dict[str, Any]:
        url = f"{self.base_api}/api/Order/cancel"
        payload = {"accountId": account_id, "orderId": order_id}
        r = self.session.post(url, headers=self._headers(), json=payload, timeout=15)
        r.raise_for_status()
        data = r.json()
        if not data.get("success"):
            raise RuntimeError(f"Order cancel failed: {data}")
        return data

        # ---- Positions ----
    def search_open_positions(self, account_id: int):
        url = f"{self.base_api}/api/Position/searchOpen"
        r = self.session.post(url, headers=self._headers(), json={"accountId": account_id}, timeout=15)
        r.raise_for_status()
        data = r.json()
        if not data.get("success"):
            raise RuntimeError(f"Positions failed: {data}")
        return data.get("positions", [])

    # ---- Orders (extras) ----
    def search_open_orders(self, account_id: int):
        url = f"{self.base_api}/api/Order/searchOpen"
        r = self.session.post(url, headers=self._headers(), json={"accountId": account_id}, timeout=15)
        r.raise_for_status()
        data = r.json()
        if not data.get("success"):
            raise RuntimeError(f"Order searchOpen failed: {data}")
        return data.get("orders", [])

    def search_orders(self, account_id: int, start_iso: str, end_iso: str | None = None):
        url = f"{self.base_api}/api/Order/search"
        payload = {"accountId": account_id, "startTimestamp": start_iso}
        if end_iso: payload["endTimestamp"] = end_iso
        r = self.session.post(url, headers=self._headers(), json=payload, timeout=20)
        r.raise_for_status()
        data = r.json()
        if not data.get("success"):
            raise RuntimeError(f"Order search failed: {data}")
        return data.get("orders", [])

    # ---- Trades ----
    def search_trades(self, account_id: int, start_iso: str, end_iso: str | None = None):
        url = f"{self.base_api}/api/Trade/search"
        payload = {"accountId": account_id, "startTimestamp": start_iso}
        if end_iso: payload["endTimestamp"] = end_iso
        r = self.session.post(url, headers=self._headers(), json=payload, timeout=20)
        r.raise_for_status()
        data = r.json()
        if not data.get("success"):
            raise RuntimeError(f"Trade search failed: {data}")
        return data.get("trades", [])

    # ---- Contract details (tickSize/tickValue) ----
    def list_available_contracts(self, live: bool = True):
        # (ya lo tenías) – en respuestas viene "tickSize" y "tickValue"
        return super().list_available_contracts(live)  # si no lo tenés, dejá el método que ya compartí

    def search_contracts_by_id(self, contract_id: str):
        url = f"{self.base_api}/api/Contract/searchById"
        r = self.session.post(url, headers=self._headers(), json={"contractId": contract_id}, timeout=15)
        r.raise_for_status()
        data = r.json()
        if not data.get("success"):
            raise RuntimeError(f"searchById failed: {data}")
        return data.get("contracts", [])
