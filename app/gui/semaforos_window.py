# app/gui/semaforos_window.py
from __future__ import annotations

import os
from typing import Dict, Tuple, List
from datetime import datetime

import pandas as pd  # requerido por el motor (no lo usamos directo aquí)
from PySide6 import QtCore, QtWidgets
from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame, QApplication, QGridLayout
)

# Motor de mercado/indicadores compartido por GUI y estrategia
from app.services.market_monitor import MarketMonitor

# ======== Config ========
REFRESH_MS = int(os.getenv("SEMAFORO_REFRESH_MS", "5000"))  # cada 5s por defecto

# ======== Worker: obtiene snapshots y emite colores/mensajes ========
class MarketWorker(QtCore.QObject):
    """
    Pide snapshots a MarketMonitor para cada símbolo y emite:
      - updated: {"NQ": (color, label), "ES": (color, label), "__status__": (...)}
      - error:   mensajes de error
    """
    updated = Signal(dict)
    error = Signal(str)

    def __init__(self, symbols: List[str], parent=None):
        super().__init__(parent)
        # forzamos NQ y ES en ese orden
        want = ["NQ", "ES"]
        self.symbols = [s.strip().upper() for s in symbols if s.strip().upper() in want] or want

        # un monitor por símbolo (reutilizable)
        self.monitors: Dict[str, MarketMonitor] = {}

        # timer de refresco
        self.timer = QTimer()
        self.timer.setInterval(REFRESH_MS)
        self.timer.timeout.connect(self._tick)

    @QtCore.Slot()
    def start(self):
        try:
            # crear monitores
            self.monitors.clear()
            for sym in self.symbols:
                self.monitors[sym] = MarketMonitor(sym)

            # status inicial (IDs forzados vía .env si existen)
            resolved = []
            for sym, mon in self.monitors.items():
                cid = mon.contract_id or ""
                if cid:
                    resolved.append(f"{sym}→{cid}")
            if resolved:
                self.updated.emit({"__status__": ("#7f8c8d", " | ".join(resolved))})

            # arrancar
            self.timer.start()
            self._tick()  # primer tick inmediato
        except Exception as e:
            self.error.emit(str(e))

    @QtCore.Slot()
    def _tick(self):
        try:
            out: Dict[str, Tuple[str, str]] = {}

            for sym in self.symbols:
                mon = self.monitors.get(sym)
                if not mon:
                    out[sym] = ("#7f8c8d", "Monitor no inicializado")
                    continue

                snap, msg = mon.get_snapshot()
                if snap is None:
                    # gris con diagnóstico (p.ej. datos insuficientes)
                    out[sym] = ("#7f8c8d", msg)
                    continue

                # Color/label del semáforo
                out[sym] = (snap.color, snap.label)

                # ---- (OPCIONAL) lugar exacto para disparar órdenes por señal ----
                # Descomenta y agrega tu envío de orden aquí SI QUERÉS operar desde la GUI.
                #
                # if snap.signal in ("LONG", "SHORT"):
                #     try:
                #         # Ejemplo: llamar a un servicio que coloque la orden
                #         from app.trading.order_service import send_market_order  # (tu servicio)
                #         side = 0 if snap.signal == "LONG" else 1
                #         send_market_order(symbol=sym, contract_id=snap.contract_id, side=side, qty=1)
                #         # actualizar status
                #         prev_status = out.get("__status__", ("#7f8c8d", ""))
                #         txt = (prev_status[1] + " | " if prev_status[1] else "") + f"{sym}:{snap.signal}"
                #         out["__status__"] = ("#7f8c8d", txt)
                #     except Exception as ex:
                #         self.error.emit(f"{sym} order ERR: {ex}")

            # marca de tiempo en status si hubo datos
            if out:
                prev = out.get("__status__", ("#7f8c8d", ""))
                stamp = f"Actualizado: {datetime.now().strftime('%H:%M:%S')}"
                txt = (prev[1] + " | " if prev[1] else "") + stamp
                out["__status__"] = ("#7f8c8d", txt)

            self.updated.emit(out)
        except Exception as e:
            self.error.emit(str(e))

# ======== Ventana principal ========
class SemaforosWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Semáforos NQ / ES")
        self.resize(520, 260)

        root = QWidget()
        self.setCentralWidget(root)
        main = QHBoxLayout(root)

        main.addStretch(1)  # empuja todo a la derecha

        right = QVBoxLayout()
        main.addLayout(right)

        # Cabecera “NQ | ES”
        head = QHBoxLayout()
        lbl_nq = QLabel("NQ"); lbl_nq.setAlignment(Qt.AlignCenter)
        lbl_es = QLabel("ES"); lbl_es.setAlignment(Qt.AlignCenter)
        head.addWidget(lbl_nq); head.addWidget(lbl_es)
        right.addLayout(head)

        # Cuadrados de color
        grid = QGridLayout()
        self.box_nq = self._make_box()
        self.box_es = self._make_box()
        grid.addWidget(self.box_nq, 0, 0)
        grid.addWidget(self.box_es, 0, 1)
        right.addLayout(grid)

        # Mensajes (debajo de cada cuadrado)
        self.msg_nq = QLabel("—"); self.msg_nq.setWordWrap(True); self.msg_nq.setAlignment(Qt.AlignCenter)
        self.msg_es = QLabel("—"); self.msg_es.setWordWrap(True); self.msg_es.setAlignment(Qt.AlignCenter)
        det = QHBoxLayout()
        det.addWidget(self.msg_nq); det.addWidget(self.msg_es)
        right.addLayout(det)

        # Status (línea inferior)
        self.status = QLabel("Iniciando…")
        right.addWidget(self.status)

        # Worker en thread
        self.thread = QtCore.QThread(self)
        # Símbolos fijos: NQ y ES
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
        # Status (si vino)
        if "__status__" in data:
            _c, txt = data["__status__"]
            self.status.setText(txt)

        # NQ
        if "NQ" in data:
            color, detail = data["NQ"]
            self.box_nq.setStyleSheet(f"background-color: {color}; border-radius: 10px;")
            self.msg_nq.setText(detail)

        # ES
        if "ES" in data:
            color, detail = data["ES"]
            self.box_es.setStyleSheet(f"background-color: {color}; border-radius: 10px;")
            self.msg_es.setText(detail)

    @QtCore.Slot(str)
    def on_error(self, msg: str):
        self.status.setText(f"⚠️ {msg}")

# ======== Launcher ========
def run_app():
    import sys
    app = QApplication.instance() or QApplication(sys.argv)
    w = SemaforosWindow()
    w.show()
    sys.exit(app.exec())
