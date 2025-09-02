# app/brokers/projectx_api.py
from __future__ import annotations

import os
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import requests
from requests import Session
from dotenv import load_dotenv
from urllib.parse import urlparse, urlunparse

# Cargar .env si existe (no falla si no está)
load_dotenv()


def _env_bool(name: str, default: bool) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return str(val).strip().lower() in ("1", "true", "yes", "y", "on")


def _to_utc_z(ts: datetime) -> str:
    """
    Normaliza a ISO-8601 en UTC con sufijo 'Z' (no '+00:00').
    """
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    else:
        ts = ts.astimezone(timezone.utc)
    return ts.replace(microsecond=0).isoformat().replace("+00:00", "Z")


class ProjectXClient:
    """
    Cliente HTTP para TopstepX / ProjectX.

    Endpoints frecuentes:
      - Auth:      /api/Auth/loginKey, /api/Auth/validate
      - Account:   /api/Account/search
      - Contract:  /api/Contract/search, /api/Contract/searchById, /api/Contract/available
      - History:   /api/History/retrieveBars  (requiere wrapper {"request": {...}})
      - Order:     /api/Order/place, /api/Order/searchOpen, /api/Order/search, /api/Order/cancel
      - Trade:     /api/Trade/search
      - Position:  /api/Position/searchOpen
    """

    def __init__(self, session: Optional[Session] = None) -> None:
        # Permite PROJECTX_API_BASE o TOPSTEP_API en .env; por defecto, prod.
        base_env = os.getenv("PROJECTX_API_BASE") or os.getenv("TOPSTEP_API") or "https://api.topstepx.com"
        # Forzar HTTPS si viniera como http://
        u = urlparse(base_env)
        if u.scheme != "https":
            base_env = urlunparse(("https", u.netloc, u.path, u.params, u.query, u.fragment))
        self.base_api: str = base_env.rstrip("/")

        self.env: str = os.getenv("PROJECTX_ENV", "prod")
        self.user: str = os.getenv("PROJECTX_USER", "")
        self.api_key: str = os.getenv("PROJECTX_API_KEY", "")
        self.session: Session = session or requests.Session()
        self.session.headers.update({"User-Agent": "TraderDesk/1.0 (ProjectXClient)"})
        self._token: Optional[str] = None

        # Debug opcional (imprime URL+payload y cuerpo de error)
        self._debug = _env_bool("PROJECTX_DEBUG", False)

        print(f"[ProjectXClient] base_api={self.base_api} env={self.env} user={self.user[:2]}***")

    # ------------------------ Internos ------------------------

    def _headers(self) -> Dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self._token:
            h["Authorization"] = f"Bearer {self._token}"
        return h

    @staticmethod
    def _short_payload_view(data: Dict[str, Any]) -> str:
        return json.dumps({k: data.get(k) for k in ("success", "errorCode", "errorMessage", "errorMesage")})

    @staticmethod
    def _ensure_success(data: Dict[str, Any], ctx: str) -> None:
        """
        Si success != True, levanta RuntimeError con detalles.
        Acepta 'errorMessage' o el typo 'errorMesage'.
        """
        if data.get("success") is True:
            return
        emsg = data.get("errorMessage") or data.get("errorMesage") or data.get("message") or ""
        ecode = data.get("errorCode")
        short_payload = ProjectXClient._short_payload_view(data)
        raise RuntimeError(f"{ctx} failed: code={ecode} msg={emsg} payload={short_payload}")

    def _post(self, path: str, payload: Dict[str, Any], timeout: int = 30) -> Dict[str, Any]:
        url = f"{self.base_api}{path}"
        if self._debug:
            print("POST", url)
            try:
                print("payload:", json.dumps(payload, ensure_ascii=False))
            except Exception:
                print("payload: <unserializable>")

        r = self.session.post(url, headers=self._headers(), json=payload, timeout=timeout)
        if not r.ok:
            if self._debug:
                try:
                    print("resp:", r.status_code, r.json())
                except Exception:
                    print("resp:", r.status_code, r.text[:600])
            r.raise_for_status()

        data = r.json()
        self._ensure_success(data, ctx=path)
        return data

    # ------------------------ Auth ------------------------

    def login_with_key(self) -> str:
        """
        Intercambia API Key + user por token (JWT).
        Endpoint correcto: /api/Auth/loginKey
        """
        path = "/api/Auth/loginKey"
        # Intento 1: userName
        payload = {"userName": self.user, "apiKey": self.api_key}
        try:
            data = self._post(path, payload, timeout=20)
        except Exception:
            # Intento 2: email (por compatibilidad)
            payload = {"email": self.user, "apiKey": self.api_key}
            data = self._post(path, payload, timeout=20)

        token = data.get("token")
        if not token:
            raise RuntimeError(f"Auth failed: {self._short_payload_view(data)}")
        self._token = token
        return token

    def validate_token(self) -> bool:
        """Valida/renueva token actual (caduca aprox. cada 24h)."""
        path = "/api/Auth/validate"
        data = self._post(path, {}, timeout=15)
        return bool(data.get("success"))

    # ------------------------ Accounts ------------------------

    def search_accounts(self, only_active: bool = True) -> List[Dict[str, Any]]:
        """
        Devuelve lista de cuentas; usar para elegir PRACTICE/PA/FUNDED.
        """
        path = "/api/Account/search"
        payload = {"onlyActiveAccounts": bool(only_active)}
        data = self._post(path, payload, timeout=20)
        return data.get("accounts", []) or []

    # ------------------------ Contracts ------------------------

    def search_contracts(self, text: str, live: bool = True) -> List[Dict[str, Any]]:
        """
        Busca contratos por texto (símbolo/desc).
        """
        path = "/api/Contract/search"
        payload = {"text": text, "live": bool(live), "liveSubscription": bool(live)}
        data = self._post(path, payload, timeout=20)
        contracts = data.get("contracts")
        if isinstance(contracts, list):
            return contracts
        if isinstance(data, list):
            return data
        return []

    def search_contracts_by_id(self, contract_id: str) -> List[Dict[str, Any]]:
        path = "/api/Contract/searchById"
        payload = {"contractId": contract_id}
        data = self._post(path, payload, timeout=15)
        contracts = data.get("contracts")
        if isinstance(contracts, list):
            return contracts
        if isinstance(data, list):
            return data
        return []

    def list_available_contracts(self, live: bool = True) -> List[Dict[str, Any]]:
        """
        Lista contratos disponibles para tu suscripción (live / no live).
        """
        # Intento principal
        try:
            path = "/api/Contract/available"
            payload = {"live": bool(live), "liveSubscription": bool(live)}
            data = self._post(path, payload, timeout=20)
            contracts = data.get("contracts")
            if isinstance(contracts, list):
                return contracts
            if isinstance(data, list):
                return data
        except Exception:
            pass

        # Fallback: /search con texto vacío
        try:
            return self.search_contracts("", live=live)
        except Exception:
            return []

    # ------------------------ History (Bars) ------------------------

    def retrieve_bars(
        self,
        contract_id: str,
        live: bool = True,
        unit: int = 2,               # 2 = Minute
        unit_number: int = 15,       # 15m
        limit: Optional[int] = None,
        include_partial: bool = False,
        lookback_days: Optional[int] = None,
        start_iso: Optional[str] = None,
        end_iso: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        /api/History/retrieveBars requiere body con wrapper {"request": {...}} y 'limit' obligatorio.
        Enviamos SIEMPRE:
          - contractId, live, unit, unitNumber, startTime, endTime, limit
          - includePartialBar (y includePartial por compatibilidad)
          - liveSubscription (igual a 'live')
        Fallbacks:
          - reducir limit a 400 si era mayor
          - alternar live True/False
          - forzar rango (BARS_LOOKBACK_DAYS; default 30) manteniendo limit
        """
        path = "/api/History/retrieveBars"
        url = f"{self.base_api}{path}"

        def _post_bars(req_payload: Dict[str, Any]) -> List[Dict[str, Any]]:
            body = {"request": req_payload}
            if self._debug:
                print("POST", url)
                try:
                    print("payload:", json.dumps(body, ensure_ascii=False))
                except Exception:
                    print("payload: <unserializable>")

            r = self.session.post(url, headers=self._headers(), json=body, timeout=30)
            if not r.ok:
                if self._debug:
                    try:
                        print("resp:", r.status_code, r.json())
                    except Exception:
                        print("resp:", r.status_code, r.text[:600])
                r.raise_for_status()
            data = r.json()
            self._ensure_success(data, ctx=path)
            return data.get("bars") or []

        # ---------- construir request con todos los requeridos ----------
        now = datetime.now(timezone.utc)
        eff_limit = int(limit) if (limit and limit > 0) else 400

        # Normalizar start/end (usar lookback si no nos dieron start)
        def _norm_iso_z(s: Optional[str], default_dt: datetime) -> str:
            if not s:
                dt = default_dt
            else:
                try:
                    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
                except Exception:
                    dt = default_dt
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            else:
                dt = dt.astimezone(timezone.utc)
            return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")

        if lookback_days is None and not start_iso:
            lookback_days = int(os.getenv("BARS_LOOKBACK_DAYS", "2"))

        start_time_z = _norm_iso_z(start_iso, now - timedelta(days=int(lookback_days or 2)))
        end_time_z   = _norm_iso_z(end_iso, now)

        req: Dict[str, Any] = {
            "contractId": contract_id,
            "live": bool(live),
            "unit": int(unit),
            "unitNumber": int(unit_number),
            "startTime": start_time_z,
            "endTime": end_time_z,
            "limit": eff_limit,
            "includePartialBar": bool(include_partial),
            "includePartial": bool(include_partial),  # compat
            "liveSubscription": bool(live),
        }

        # ---------- intento principal ----------
        try:
            return _post_bars(req)
        except Exception:
            pass

        # 1) bajar limit a 400 si era mayor
        if req.get("limit", 400) > 400:
            req["limit"] = 400
            try:
                return _post_bars(req)
            except Exception:
                pass

        # 2) alternar live
        req["live"] = not bool(live)
        req["liveSubscription"] = not bool(live)
        try:
            return _post_bars(req)
        except Exception:
            pass

        # 3) por las dudas, refrescar rango y reintentar
        req["limit"] = 400
        req["startTime"] = _to_utc_z(now - timedelta(days=int(os.getenv("BARS_LOOKBACK_DAYS", "30"))))
        req["endTime"]   = _to_utc_z(now)
        try:
            return _post_bars(req)
        except Exception as e2:
            raise RuntimeError(f"retrieveBars failed after fallbacks: {e2}")

    # ------------------------ Orders ------------------------

    def place_order(
        self,
        account_id: int,
        contract_id: str,
        side: int,                  # 0 = Buy, 1 = Sell
        size: int,
        order_type: int,            # 1=Limit, 2=Market, 4=Stop
        limit_price: Optional[float] = None,
        stop_price: Optional[float] = None,
        linked_order_id: Optional[int] = None,
        customTag: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Coloca orden de mercado/limit/stop.
        """
        path = "/api/Order/place"
        payload: Dict[str, Any] = {
            "accountId": account_id,
            "contractId": contract_id,
            "type": int(order_type),
            "side": int(side),
            "size": int(size),
        }
        if limit_price is not None:
            payload["limitPrice"] = float(limit_price)
        if stop_price is not None:
            payload["stopPrice"] = float(stop_price)
        if linked_order_id is not None:
            payload["linkedOrderId"] = int(linked_order_id)
        if customTag:
            payload["customTag"] = str(customTag)

        data = self._post(path, payload, timeout=20)
        return data

    def cancel_order(self, account_id: int, order_id: int) -> Dict[str, Any]:
        path = "/api/Order/cancel"
        payload = {"accountId": account_id, "orderId": int(order_id)}
        data = self._post(path, payload, timeout=15)
        return data

    def search_open_orders(self, account_id: int) -> List[Dict[str, Any]]:
        path = "/api/Order/searchOpen"
        payload = {"accountId": account_id}
        data = self._post(path, payload, timeout=20)
        return data.get("orders", []) or []

    def search_orders(self, account_id: int, start_iso: str, end_iso: Optional[str] = None) -> List[Dict[str, Any]]:
        path = "/api/Order/search"
        payload: Dict[str, Any] = {"accountId": account_id, "startTimestamp": start_iso}
        if end_iso:
            payload["endTimestamp"] = end_iso
        data = self._post(path, payload, timeout=20)
        return data.get("orders", []) or []

    # ------------------------ Trades ------------------------

    def search_trades(self, account_id: int, start_iso: str, end_iso: Optional[str] = None) -> List[Dict[str, Any]]:
        path = "/api/Trade/search"
        payload: Dict[str, Any] = {"accountId": account_id, "startTimestamp": start_iso}
        if end_iso:
            payload["endTimestamp"] = end_iso
        data = self._post(path, payload, timeout=20)
        return data.get("trades", []) or []

    # ------------------------ Positions ------------------------

    def search_open_positions(self, account_id: int) -> List[Dict[str, Any]]:
        path = "/api/Position/searchOpen"
        payload = {"accountId": account_id}
        data = self._post(path, payload, timeout=15)
        return data.get("positions", []) or []
