# app/gui/semaforos_window.py
from __future__ import annotations

import sys, os, csv, pathlib
from typing import Dict, Tuple

from PySide6 import QtCore, QtWidgets
from app.services.market_monitor import MarketMonitor

# --- Carpeta y archivo de log de arranque ---
LOG_DIR = pathlib.Path(os.getenv("EMA_LOG_DIR", "logs"))
LOG_FILE = LOG_DIR / "ema_startup.csv"

COLOR_MAP = {
    "green":  "#22c55e",
    "yellow": "#eab308",
    "red":    "#ef4444",
    "gray":   "#9ca3af",
}

def fmt_num(val: float, decs: int) -> str:
    """Formatea con coma decimal y decimales indicados (p.ej. 23434,75)."""
    s = f"{val:.{decs}f}"
    return s.replace(".", ",")

def fmt_price(val: float) -> str:
    """Precio con 2 decimales y coma."""
    return fmt_num(val, 2)


class MarketWorker(QtCore.QObject):
    """
    Worker que corre en un QThread.
    - Descarga snapshot desde la API cada 1s por símbolo (MNQ y ES).
    - Emite colores, contractId y los 3 casilleros (EMA50, EMA200, Precio).
    """
    # {"MNQ": (color, info, ema50_str, ema200_str, price_str), "ES": (...)}
    updated = QtCore.Signal(dict)
    error   = QtCore.Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.monitors = {
            "MNQ": MarketMonitor("MNQ"),
            "ES":  MarketMonitor("ES"),
        }
        # Timer de actualización: 1 segundo
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(1000)  # 1s
        self.timer.timeout.connect(self._tick)

    @QtCore.Slot()
    def start(self) -> None:
        self._tick()
        self.timer.start()

    @QtCore.Slot()
    def _tick(self) -> None:
        out: Dict[str, Tuple[str, str, str, str, str]] = {}
        try:
            for name, mon in self.monitors.items():
                snap, msg = mon.get_snapshot()
                if not snap:
                    print(f"[{name}] WARN: {msg}")
                    out[name] = ("gray", msg, "", "", "")
                    continue

                # === Precio en vivo (1m parcial) ===
                live_px = None
                try:
                    bars1m = mon.px.retrieve_bars(
                        contract_id=mon.contract_id,
                        live=False,                # o True si tenés Live market data habilitado
                        unit=2,                    # Minute
                        unit_number=1,             # 1m
                        include_partial=True,      # parcial (casi tick-by-tick)
                        limit=1,
                        lookback_days=1,
                    )
                    if bars1m:
                        live_px = float(bars1m[-1]["c"])
                except Exception as e:
                    # si falla, seguimos con el close de la última vela cerrada
                    live_px = None

                display_px = live_px if live_px is not None else snap.close

                # Log a consola: mostramos close (última cerrada) y live (si hay)
                if live_px is not None:
                    print(
                    f"[{name}] as_of={snap.as_of} close(15m)={snap.close:.2f} "
                    f"live(1m)={live_px:.2f} ema50={snap.ema50:.2f} ema200={snap.ema200:.2f} "
                    f"color={snap.color} signal={snap.signal}"
                )
            else:
                print(
                    f"[{name}] as_of={snap.as_of} close(15m)={snap.close:.2f} "
                    f"ema50={snap.ema50:.2f} ema200={snap.ema200:.2f} "
                    f"color={snap.color} signal={snap.signal}"
                )

            info_text   = snap.contract_id or snap.message or ""
            ema50_text  = f"EMA 50: {fmt_num(snap.ema50, 2)}"
            ema200_text = f"EMA 200: {fmt_num(snap.ema200, 2)}"
            price_text  = f"Precio: {fmt_price(display_px)}"

            out[name] = (snap.color, info_text, ema50_text, ema200_text, price_text)

            self.updated.emit(out)

        except Exception as e:
            self.error.emit(str(e))
            print(f"[MarketWorker][ERR] {e}")



class MainWindow(QtWidgets.QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("TraderDesk — Semáforos")
        self.resize(780, 380)

        # ---------- UI ----------
        central = QtWidgets.QWidget(self)
        self.setCentralWidget(central)
        root = QtWidgets.QHBoxLayout(central)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(12)

        left_spacer = QtWidgets.QWidget()
        left_spacer.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Preferred)
        root.addWidget(left_spacer)

        right_panel = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(right_panel)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)

        # Encabezado: MNQ | ES
        header = QtWidgets.QHBoxLayout()
        lbl_mnq_header = QtWidgets.QLabel("MNQ")
        lbl_es_header  = QtWidgets.QLabel("ES")
        font = lbl_mnq_header.font()
        font.setPointSize(12)
        font.setBold(True)
        for lbl in (lbl_mnq_header, lbl_es_header):
            lbl.setFont(font)
            lbl.setAlignment(QtCore.Qt.AlignCenter)
        header.addWidget(lbl_mnq_header, 1)
        header.addWidget(lbl_es_header, 1)
        v.addLayout(header)

        # Fila de casilleros (cuadrados)
        boxes = QtWidgets.QHBoxLayout()
        self.box_mnq = QtWidgets.QFrame()
        self.box_es  = QtWidgets.QFrame()
        for box in (self.box_mnq, self.box_es):
            box.setFixedSize(72, 72)
            box.setStyleSheet("background-color: #9ca3af; border-radius: 10px;")
        boxes.addWidget(self.box_mnq, 1, QtCore.Qt.AlignCenter)
        boxes.addWidget(self.box_es, 1, QtCore.Qt.AlignCenter)
        v.addLayout(boxes)

        # Fila de contractId / mensaje
        info_row = QtWidgets.QHBoxLayout()
        self.lbl_mnq_info = QtWidgets.QLabel("—")
        self.lbl_es_info  = QtWidgets.QLabel("—")
        for lbl in (self.lbl_mnq_info, self.lbl_es_info):
            lbl.setAlignment(QtCore.Qt.AlignCenter)
            f = lbl.font(); f.setPointSize(9); lbl.setFont(f)
        info_row.addWidget(self.lbl_mnq_info, 1)
        info_row.addWidget(self.lbl_es_info, 1)
        v.addLayout(info_row)

        # EMA50 (amarillo)
        row_ema50 = QtWidgets.QHBoxLayout()
        self.lbl_mnq_e50 = QtWidgets.QLabel("EMA 50: —")
        self.lbl_es_e50  = QtWidgets.QLabel("EMA 50: —")
        for lbl in (self.lbl_mnq_e50, self.lbl_es_e50):
            lbl.setAlignment(QtCore.Qt.AlignCenter)
            lbl.setStyleSheet("color: #eab308; font-weight: 600;")
        row_ema50.addWidget(self.lbl_mnq_e50, 1)
        row_ema50.addWidget(self.lbl_es_e50, 1)
        v.addLayout(row_ema50)

        # EMA200 (rojo)
        row_ema200 = QtWidgets.QHBoxLayout()
        self.lbl_mnq_e200 = QtWidgets.QLabel("EMA 200: —")
        self.lbl_es_e200  = QtWidgets.QLabel("EMA 200: —")
        for lbl in (self.lbl_mnq_e200, self.lbl_es_e200):
            lbl.setAlignment(QtCore.Qt.AlignCenter)
            lbl.setStyleSheet("color: #ef4444; font-weight: 600;")
        row_ema200.addWidget(self.lbl_mnq_e200, 1)
        row_ema200.addWidget(self.lbl_es_e200, 1)
        v.addLayout(row_ema200)

        # Precio (blanco)
        row_price = QtWidgets.QHBoxLayout()
        self.lbl_mnq_px = QtWidgets.QLabel("Precio: —")
        self.lbl_es_px  = QtWidgets.QLabel("Precio: —")
        for lbl in (self.lbl_mnq_px, self.lbl_es_px):
            lbl.setAlignment(QtCore.Qt.AlignCenter)
            self.lbl_mnq_px.setStyleSheet("color: #ffffff; font-weight: 600;")
            self.lbl_es_px.setStyleSheet("color: #ffffff; font-weight: 600;")
        row_price.addWidget(self.lbl_mnq_px, 1)
        row_price.addWidget(self.lbl_es_px, 1)
        v.addLayout(row_price)

        root.addWidget(right_panel, 0, QtCore.Qt.AlignTop | QtCore.Qt.AlignRight)

        # ---------- Worker/Thread ----------
        self.worker = MarketWorker()
        self.thread = QtCore.QThread(self)
        self.worker.moveToThread(self.thread)
        self.worker.updated.connect(self.on_updated)
        self.worker.error.connect(self.on_error)
        self.thread.started.connect(self.worker.start)

        # Log de arranque (una sola vez)
        self._log_startup_snapshots()

        self.thread.start()

    # ---------- Log de arranque ----------
    def _log_startup_snapshots(self) -> None:
        """
        Calcula el snapshot actual de MNQ y ES y lo guarda una sola vez
        en logs/ema_startup.csv al abrir la app.
        """
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            new_file = not LOG_FILE.exists()

            rows = []
            for name in ("MNQ", "ES"):
                mon = self.worker.monitors[name]
                snap, msg = mon.get_snapshot()
                if not snap:
                    print(f"[{name}] STARTUP LOG WARN: {msg}")
                    continue
                rows.append([
                    snap.as_of, name, snap.contract_id,
                    fmt_num(snap.close, 2), fmt_num(snap.ema50, 2), fmt_num(snap.ema200, 2), str(snap.bars)
                ])

            if rows:
                with LOG_FILE.open("a", newline="", encoding="utf-8") as f:
                    w = csv.writer(f)
                    if new_file:
                        w.writerow(["timestamp_utc","symbol","contract_id","close","ema50","ema200","bars"])
                    for r in rows:
                        w.writerow(r)

                print(f"[STARTUP LOG] Escribí {len(rows)} fila(s) en {LOG_FILE}")
            else:
                print("[STARTUP LOG] No se escribieron filas (sin snapshot válido).")

        except Exception as e:
            print("[STARTUP LOG][ERR]", e)

    # ---------- Slots de GUI ----------
    @QtCore.Slot(dict)
    def on_updated(self, data: Dict[str, Tuple[str, str, str, str, str]]):
        # MNQ
        if "MNQ" in data:
            color, info, e50, e200, px = data["MNQ"]
            self.box_mnq.setStyleSheet(
                f"background-color: {COLOR_MAP.get(color, '#9ca3af')}; border-radius: 10px;"
            )
            self.lbl_mnq_info.setText(info)
            self.lbl_mnq_e50.setText(e50)
            self.lbl_mnq_e200.setText(e200)
            self.lbl_mnq_px.setText(px)

        # ES
        if "ES" in data:
            color, info, e50, e200, px = data["ES"]
            self.box_es.setStyleSheet(
                f"background-color: {COLOR_MAP.get(color, '#9ca3af')}; border-radius: 10px;"
            )
            self.lbl_es_info.setText(info)
            self.lbl_es_e50.setText(e50)
            self.lbl_es_e200.setText(e200)
            self.lbl_es_px.setText(px)

    @QtCore.Slot(str)
    def on_error(self, msg: str):
        print("[GUI][ERR]", msg)

    def closeEvent(self, event) -> None:
        try:
            if self.worker.timer.isActive():
                self.worker.timer.stop()
            self.thread.quit()
            self.thread.wait(1500)
        except Exception:
            pass
        super().closeEvent(event)


def run_app():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    w = MainWindow()
    w.show()
    sys.exit(app.exec())
