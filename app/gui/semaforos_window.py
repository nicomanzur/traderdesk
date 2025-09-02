# app/gui/semaforos_window.py
from __future__ import annotations

import sys
from typing import Dict, Tuple

from PySide6 import QtCore, QtWidgets
from app.services.market_monitor import MarketMonitor


# Colores del semáforo
COLOR_MAP = {
    "green":  "#22c55e",  # verde
    "yellow": "#eab308",  # amarillo
    "red":    "#ef4444",  # rojo
    "gray":   "#9ca3af",  # gris (sin datos / error)
}


class MarketWorker(QtCore.QObject):
    """
    Worker que corre en un QThread.
    Cada 5s consulta NQ y ES, emite colores/labels y loguea close/ema50/ema200.
    """
    updated = QtCore.Signal(dict)   # Dict[str, Tuple[str, str]] -> {"NQ": (color, info), "ES": ...}
    error   = QtCore.Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        # Podés cambiar "MNQ" por "NQ" si tu monitor lo espera así.
        self.monitors = {
            "NQ": MarketMonitor("MNQ"),
            "ES": MarketMonitor("ES"),
        }
        self.timer = QtCore.QTimer(self)     # timer en el hilo del worker
        self.timer.setInterval(5000)         # 5000 ms = 5s
        self.timer.timeout.connect(self._tick)

    @QtCore.Slot()
    def start(self) -> None:
        """Arranca el ciclo. Hace un tick inmediato y luego cada 5s."""
        self._tick()
        self.timer.start()

    @QtCore.Slot()
    def _tick(self) -> None:
        out: Dict[str, Tuple[str, str]] = {}
        try:
            for name, mon in self.monitors.items():
                snap, msg = mon.get_snapshot()
                if not snap:
                    # casillero gris y mensaje de estado debajo
                    print(f"[{name}] WARN: {msg}")
                    out[name] = ("gray", msg)
                    continue

                # Log de debug a consola (close, ema50, ema200, color, señal)
                print(
                    f"[{name}] {snap.as_of} "
                    f"close={snap.close:.2f} ema50={snap.ema50:.2f} ema200={snap.ema200:.2f} "
                    f"color={snap.color} signal={snap.signal}"
                )

                # Texto debajo del casillero (contractId o mensaje)
                info_text = snap.contract_id or snap.message or ""
                out[name] = (snap.color, info_text)

            self.updated.emit(out)

        except Exception as e:
            self.error.emit(str(e))
            print(f"[MarketWorker][ERR] {e}")


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("TraderDesk — Semáforos")
        self.resize(640, 300)

        # ---------- UI ----------
        central = QtWidgets.QWidget(self)
        self.setCentralWidget(central)
        root = QtWidgets.QHBoxLayout(central)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(12)

        # Espaciador para empujar el panel a la derecha (parte superior derecha)
        left_spacer = QtWidgets.QWidget()
        left_spacer.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Preferred)
        root.addWidget(left_spacer)

        # Panel derecho con títulos NQ/ES y casilleros
        right_panel = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(right_panel)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)

        # Encabezado con dos columnas: NQ | ES
        header = QtWidgets.QHBoxLayout()
        lbl_nq_header = QtWidgets.QLabel("NQ")
        lbl_es_header = QtWidgets.QLabel("ES")
        font = lbl_nq_header.font()
        font.setPointSize(12)
        font.setBold(True)
        lbl_nq_header.setFont(font)
        lbl_es_header.setFont(font)
        lbl_nq_header.setAlignment(QtCore.Qt.AlignCenter)
        lbl_es_header.setAlignment(QtCore.Qt.AlignCenter)
        header.addWidget(lbl_nq_header, 1)
        header.addWidget(lbl_es_header, 1)
        v.addLayout(header)

        # Fila con los casilleros (cuadrados)
        boxes = QtWidgets.QHBoxLayout()
        self.box_nq = QtWidgets.QFrame()
        self.box_es = QtWidgets.QFrame()
        for box in (self.box_nq, self.box_es):
            box.setFixedSize(64, 64)
            box.setStyleSheet("background-color: #9ca3af; border-radius: 8px;")  # gris inicial
        boxes.addWidget(self.box_nq, 1, QtCore.Qt.AlignCenter)
        boxes.addWidget(self.box_es, 1, QtCore.Qt.AlignCenter)
        v.addLayout(boxes)

        # Fila con labels debajo (contractId o mensaje)
        info_row = QtWidgets.QHBoxLayout()
        self.lbl_nq = QtWidgets.QLabel("—")
        self.lbl_es = QtWidgets.QLabel("—")
        for lbl in (self.lbl_nq, self.lbl_es):
            lbl.setAlignment(QtCore.Qt.AlignCenter)
            f = lbl.font()
            f.setPointSize(9)
            lbl.setFont(f)
        info_row.addWidget(self.lbl_nq, 1)
        info_row.addWidget(self.lbl_es, 1)
        v.addLayout(info_row)

        root.addWidget(right_panel, 0, QtCore.Qt.AlignTop | QtCore.Qt.AlignRight)

        # ---------- Worker/Thread ----------
        self.worker = MarketWorker()
        self.thread = QtCore.QThread(self)
        self.worker.moveToThread(self.thread)

        # señales
        self.worker.updated.connect(self.on_updated)
        self.worker.error.connect(self.on_error)
        self.thread.started.connect(self.worker.start)

        self.thread.start()

    @QtCore.Slot(dict)
    def on_updated(self, data: Dict[str, Tuple[str, str]]):
        """
        data: {"NQ": (color, info), "ES": (color, info)}
        """
        # NQ
        if "NQ" in data:
            color, info = data["NQ"]
            self.box_nq.setStyleSheet(
                f"background-color: {COLOR_MAP.get(color, '#9ca3af')}; border-radius: 8px;"
            )
            self.lbl_nq.setText(info)

        # ES
        if "ES" in data:
            color, info = data["ES"]
            self.box_es.setStyleSheet(
                f"background-color: {COLOR_MAP.get(color, '#9ca3af')}; border-radius: 8px;"
            )
            self.lbl_es.setText(info)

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
