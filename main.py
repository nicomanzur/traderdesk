# main.py
from __future__ import annotations
import sys, pathlib

# Asegurar que la RAÍZ del repo esté en sys.path (robusto si ejecutás desde otra carpeta)
PROJECT_ROOT = pathlib.Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.gui.semaforos_window import run_app

if __name__ == "__main__":
    run_app()
