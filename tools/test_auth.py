# tools/test_auth.py
from __future__ import annotations
import sys, pathlib

# Asegurar que la RAÍZ del repo esté en sys.path
ROOT = pathlib.Path(__file__).resolve().parents[1]  # .../traderdesk
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.brokers.projectx_api import ProjectXClient

def main():
    px = ProjectXClient()
    print("Intentando login en:", px.base_api)
    print("Usuario:", px.user)
    print("----")
    token = px.login_with_key()
    print("Token (primeros 20):", (token or "")[:20])
    ok = px.validate_token()
    print("validate_token:", ok)

if __name__ == "__main__":
    main()
