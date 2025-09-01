# app/gui/semaforos_window.py
from __future__ import annotations
import os
from typing import Dict, Tuple, List, Optional
from datetime import datetime, timezone

import pandas as pd
from PySide6 import QtCore, QtWidgets
from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame, QApplication, QGroupBox, QGridLayout
)

from app.brokers.projectx_api import ProjectXClient
from app.trading.live_runner import choose_active_contract

REFRESH_MS = 5000  # 5s

# sinónimos por índice: probamos en este orden
FAMILIES = {
    "NQ": {"CON.F.US.MNQ.U25"},   # E-mini / Micro Nasdaq-100
    "ES": {"CON.F.US.EP.U25"},   # E-mini / Micro S&P 500
}
SYNONYMS = {
    "NQ": ["CON.F.US.MNQ.U25"],   # mini/e-mini/micro según catálogo
    "ES": ["CON.F.US.EP.U25"],    # e-mini puede verse como EP en contratos
}


def _ema(series: pd.Series, n: int) -> pd.Series:
    return series.ewm(span=n, adjust=False, min_periods=n).mean()

def _build_df_from_bars(bars: List[Dict]) -> pd.DataFrame:
    if not bars:
        return pd.DataFrame()
    df = pd.DataFrame(bars).rename(columns={
        "t":"datetime","o":"open","h":"high","l":"low","c":"close","v":"volume"
    })
    df["datetime"] = pd.to_datetime(df["datetime"], utc=True)
    return df.sort_values("datetime").reset_index(drop=True)

def _within_zone(price: float, ema50: float, ema200: float) -> bool:
    lo, hi = (ema50, ema200) if ema50 <= ema200 else (ema200, ema50)
    return (price >= lo) and (price <= hi)

def compute_color_for_symbol(df: pd.DataFrame) -> Tuple[str, str]:
    """
    Devuelve (color, detalle) según tu consigna.

    Regla aplicada (interpretación consistente con tu descripción):
    - Amarillo: la vela anterior NO cerró entre EMA50 y EMA200 PERO el precio actual sí está entre ellas
      (usamos la close de la barra parcial como precio actual).
    - Verde:   el precio actual está entre EMA50/200 Y la vela anterior cerró por debajo de EMA50.
    - Rojo:    resto de casos (incluye precio actual fuera de la “zona” o la vela previa cerrando por encima de EMA50).

    Nota: si no hay datos suficientes para EMAs (<=200), devolvemos gris.
    """
    if df.empty or len(df) < 205:
        return ("#7f8c8d", "Datos insuficientes (necesito ≥205 velas 15m)")

    # Calculamos EMAs por-barra
    df = df.copy()
    df["ema50"]  = _ema(df["close"], 50)
    df["ema200"] = _ema(df["close"], 200)

    prev = df.iloc[-2]
    curr = df.iloc[-1]

    prev_close = float(prev["close"])
    prev_e50   = float(prev["ema50"])
    prev_e200  = float(prev["ema200"])
    curr_price = float(curr["close"])         # close de la barra en formación (includePartial)
    curr_e50   = float(curr["ema50"])
    curr_e200  = float(curr["ema200"])

    prev_in_zone = _within_zone(prev_close, prev_e50, prev_e200)
    curr_in_zone = _within_zone(curr_price, curr_e50, curr_e200)

    # Amarillo: antes fuera, ahora dentro
    if (not prev_in_zone) and curr_in_zone:
        return ("#f1c40f", f"Amarillo: Prev fuera, precio actual dentro [{min(curr_e50,curr_e200):.2f}-{max(curr_e50,curr_e200):.2f}]")

    # Verde: actual dentro y vela previa cerró por debajo de la EMA50 (según consigna)
    if curr_in_zone and (prev_close < prev_e50):
        return ("#2ecc71", "Verde: Prev < EMA50 y precio actual dentro de la zona")

    # Rojo: resto (incluye actual fuera de zona)
    return ("#e74c3c", "Rojo: condiciones de Verde/Amarillo no se cumplen")

class MarketWorker(QtCore.QObject):
    updated = Signal(dict)  # { "NQ": (color, detalle), "ES": (color, detalle) }
    error   = Signal(str)

    def __init__(self, symbols: List[str], parent=None):
        super().__init__(parent)
        self.symbols = [s.upper().strip() for s in symbols if s.strip()]
        self.timer = QTimer()
        self.timer.setInterval(REFRESH_MS)
        self.timer.timeout.connect(self._tick)
        self.px = None
        self.contract_ids: Dict[str, str] = {}
        self.live_flag = os.getenv("BARS_USE_LIVE", "false").lower() == "true"
        # Para acercarnos al “precio actual”, traemos la barra parcial
        self.include_partial = True
        
    def _resolve_contract_id(self, sym: str) -> str:
        # Orden de prueba: primero el flag preferido, luego el inverso
        for live_try in (self.live_flag, not self.live_flag):
            # 1) intentar con helper del runner
            try:
                cid, _tick, _c = choose_active_contract(self.px, sym, live_try)
                if cid:
                    return cid
            except Exception:
                pass

            # 2) probar sinónimos (NQ→NQ/ENQ/MNQ, ES→ES/EP/MES)
            for term in SYNONYMS.get(sym, [sym]):
                try:
                    data = self.px.search_contracts(term, live=live_try)
                    contracts = data if isinstance(data, list) else data.get("contracts", [])
                    if not contracts:
                        continue
                    active = [c for c in contracts if c.get("activeContract")] or contracts
                    cid = active[0].get("id")
                    if cid:
                        return cid
                except Exception:
                    continue

        # IMPORTANTE: este raise debe quedar DENTRO del método (8 espacios de sangría)
        msg = (
            f"Sin contratos para {sym} "
            f"(probé live={self.live_flag} y {not self.live_flag}; "
            f"términos {SYNONYMS.get(sym, [sym])})"
        )
        raise RuntimeError(msg)





    @QtCore.Slot()
    def start(self):
        try:
            self.px = ProjectXClient()
            self.px.login_with_key()

            # Resolver contractId por símbolo (robusto)
            self.contract_ids.clear()
            resolved = []
            for sym in self.symbols:
                try:
                    cid = self._resolve_contract_id(sym)
                    self.contract_ids[sym] = cid
                    resolved.append(f"{sym}→{cid}")
                except Exception as e:
                    self.error.emit(f"No pude resolver contractId para {sym}: {e}")

            # mostrar en status qué resolvimos (lo verá la ventana)
            if resolved:
                self.updated.emit({ "__status__": ("#7f8c8d", " | ".join(resolved)) })

            self.timer.start()
            self._tick()  # tick inicial
        except Exception as e:
            self.error.emit(str(e))


    @QtCore.Slot()
    def _tick(self):
        try:
            # out: {"NQ": (color, detalle), "ES": (color, detalle)}
            #     además puede incluir "__status__" con mensajes de resolución
            out: Dict[str, Tuple[str, str]] = {}

            for sym in self.symbols:
                cid = self.contract_ids.get(sym)

                # Si aún no tenemos contractId, intentá resolverlo ahora
                if not cid:
                    try:
                        cid = self._resolve_contract_id(sym)
                        self.contract_ids[sym] = cid
                        # Anotamos en status que se resolvió en caliente
                        prev_status = out.get("__status__", ("#7f8c8d", ""))
                        new_txt = (prev_status[1] + " | " if prev_status[1] else "") + f"Resuelto {sym}→{cid}"
                        out["__status__"] = ("#7f8c8d", new_txt)
                    except Exception:
                        # No se pudo resolver en este tick
                        out[sym] = ("#7f8c8d", "Sin contractId")
                        continue

                # Traer barras y calcular color
                df = self._fetch_df(cid)
                color, detail = compute_color_for_symbol(df)
                out[sym] = (color, detail)

            # Emitimos actualización a la GUI
            self.updated.emit(out)

        except Exception as e:
            self.error.emit(str(e))


class SemaforosWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Semáforos NQ / ES")
        self.resize(520, 260)

        symbols_env = os.getenv("SYMBOLS", "NQ,ES")
        self.symbols = [s.strip().upper() for s in symbols_env.split(",") if s.strip()]
        # Forzamos exactamente NQ y ES (según tu pedido)
        want = ["NQ", "ES"]
        self.symbols = [s for s in self.symbols if s in want] or want

        # --- UI principal ---
        root = QWidget(); self.setCentralWidget(root)
        main = QHBoxLayout(root)

        main.addStretch(1)  # empuja a la derecha

        right = QVBoxLayout()
        main.addLayout(right)

        # Cabecera “NQ | ES”
        head = QHBoxLayout()
        self.lbl_nq = QLabel("NQ"); self.lbl_nq.setAlignment(Qt.AlignCenter)
        self.lbl_es = QLabel("ES"); self.lbl_es.setAlignment(Qt.AlignCenter)
        head.addWidget(self.lbl_nq); head.addWidget(self.lbl_es)
        right.addLayout(head)

        # Cuadrados de color
        grid = QGridLayout()
        self.box_nq = self._make_box()
        self.box_es = self._make_box()
        grid.addWidget(self.box_nq, 0, 0)
        grid.addWidget(self.box_es, 0, 1)
        right.addLayout(grid)

        # Detalle corto debajo (opcional)
        self.msg_nq = QLabel("—"); self.msg_nq.setWordWrap(True); self.msg_nq.setAlignment(Qt.AlignCenter)
        self.msg_es = QLabel("—"); self.msg_es.setWordWrap(True); self.msg_es.setAlignment(Qt.AlignCenter)
        det = QHBoxLayout()
        det.addWidget(self.msg_nq); det.addWidget(self.msg_es)
        right.addLayout(det)

        # Estado / errores
        self.status = QLabel("Iniciando…")
        right.addWidget(self.status)

        # Worker en thread
        self.thread = QtCore.QThread(self)
        self.worker = MarketWorker(["NQ", "ES"])
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.start)
        self.worker.updated.connect(self.on_updated)
        self.worker.error.connect(self.on_error)
        self.thread.start()

    def _make_box(self) -> QFrame:
        f = QFrame()
        f.setFixedSize(90, 90)
        f.setFrameShape(QFrame.StyledPanel)
        f.setStyleSheet("background-color: #7f8c8d; border-radius: 10px;")
        return f

    @QtCore.Slot(dict)
    def on_updated(self, data: Dict[str, Tuple[str, str]]):
        # status interno (clave especial)
        if "__status__" in data:
            _c, txt = data["__status__"]
            self.status.setText(txt)

        if "NQ" in data:
            color, detail = data["NQ"]
            self.box_nq.setStyleSheet(f"background-color: {color}; border-radius: 10px;")
            self.msg_nq.setText(detail)
        if "ES" in data:
            color, detail = data["ES"]
            self.box_es.setStyleSheet(f"background-color: {color}; border-radius: 10px;")
            self.msg_es.setText(detail)

        # si hubo update normal, marca hora
        if data:
            self.status.setText(f"Actualizado: {datetime.now().strftime('%H:%M:%S')}")


    @QtCore.Slot(str)
    def on_error(self, msg: str):
        self.status.setText(f"⚠️ {msg}")

def run_app():
    import sys
    app = QApplication.instance() or QApplication(sys.argv)
    w = SemaforosWindow()
    w.show()
    sys.exit(app.exec())