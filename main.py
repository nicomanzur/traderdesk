import sys
from pathlib import Path
from app.gui.main_window import run_app
# Asegura rutas relativas correctas
BASE_DIR = Path(__file__).resolve().parent
sys.path.append(str(BASE_DIR))

from app.core.db import init_db
from app.gui.main_window import run_app
from app.gui.semaforos_window import run_app

def main():
    # Crear carpetas necesarias
    (BASE_DIR / "storage").mkdir(exist_ok=True)
    (BASE_DIR / "data" / "raw").mkdir(parents=True, exist_ok=True)
    (BASE_DIR / "logs").mkdir(exist_ok=True)

    # Inicializa DB si no existe
    init_db(BASE_DIR / "storage" / "traderdesk.db")

    # Lanza la GUI
    run_app()

if __name__ == "__main__":
    main()
