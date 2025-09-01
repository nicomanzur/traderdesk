# app/gui/main_window.py
from __future__ import annotations
import os, sys, threading, uuid
from pathlib import Path
from datetime import datetime, timedelta, timezone

from PySide6 import QtCore, QtWidgets
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
    QLineEdit, QCheckBox, QLabel, QPlainTextEdit, QGroupBox, QFormLayout, QSpinBox
)

from app.brokers.projectx_api import ProjectXClient
from app.trading.live_runner import run_live_multi

class MainWindow(QMainWindow):
    log_signal = Signal(str)
    enable_controls_signal = Signal(bool)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("TraderDesk – Live & Practice")
        self.resize(980, 680)

        # Estado de thread
        self._live_thread: threading.Thread | None = None
        self._stop_event: threading.Event | None = None

        # --- UI ---
        root = QWidget()
        self.setCentralWidget(root)
        main = QVBoxLayout(root)

        # Barra superior (símbolos y DRY_RUN)
        top_row = QHBoxLayout()
        main.addLayout(top_row)

        top_row.addWidget(QLabel("Símbolos (coma):"))
        self.symbols_edit = QLineEdit(os.getenv("SYMBOLS", "MNQ,ES"))
        self.symbols_edit.setPlaceholderText("MNQ,ES")
        top_row.addWidget(self.symbols_edit, 1)

        self.dry_chk = QCheckBox("DRY_RUN")
        self.dry_chk.setChecked(os.getenv("DRY_RUN", "true").lower() == "true")
        top_row.addWidget(self.dry_chk)

        self.start_btn = QPushButton("▶ Start Live")
        self.stop_btn  = QPushButton("■ Stop Live")
        self.stop_btn.setEnabled(False)
        top_row.addWidget(self.start_btn)
        top_row.addWidget(self.stop_btn)

        # Panel PRACTICE
        practice_box = QGroupBox("Enviar órdenes PRACTICE (NQ / ES)")
        main.addWidget(practice_box)
        form = QFormLayout(practice_box)

        self.acc_filter = QLineEdit(os.getenv("ACCOUNT_NAME_FILTER", "practice"))
        form.addRow("Filtro cuenta (nombre contiene):", self.acc_filter)

        practice_row = QHBoxLayout()
        form.addRow("Acciones:", practice_row)

        self.qty_nq = QSpinBox(); self.qty_nq.setRange(1, 100); self.qty_nq.setValue(int(os.getenv("ORDER_SIZE_NQ", "1")))
        self.qty_es = QSpinBox(); self.qty_es.setRange(1, 100); self.qty_es.setValue(int(os.getenv("ORDER_SIZE_ES", "1")))
        self.btn_mkt_nq = QPushButton("NQ Market BUY")
        self.btn_mkt_es = QPushButton("ES Market BUY")
        self.auto_flatten = QCheckBox("Flatten automático")
        self.auto_flatten.setChecked(os.getenv("AUTO_FLATTEN", "true").lower() == "true")

        practice_row.addWidget(QLabel("Q NQ:")); practice_row.addWidget(self.qty_nq)
        practice_row.addWidget(self.btn_mkt_nq)
        practice_row.addSpacing(20)
        practice_row.addWidget(QLabel("Q ES:")); practice_row.addWidget(self.qty_es)
        practice_row.addWidget(self.btn_mkt_es)
        practice_row.addSpacing(20)
        practice_row.addWidget(self.auto_flatten)

        # Consola de logs
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        main.addWidget(self.log, 1)

        # Conexiones
        self.start_btn.clicked.connect(self.on_start)
        self.stop_btn.clicked.connect(self.on_stop)
        self.btn_mkt_nq.clicked.connect(lambda: self.on_send_practice("NQ", self.qty_nq.value()))
        self.btn_mkt_es.clicked.connect(lambda: self.on_send_practice("ES", self.qty_es.value()))
        self.log_signal.connect(self.on_log)
        self.enable_controls_signal.connect(self.enable_controls)

    # ---------- helpers GUI ----------
    @QtCore.Slot(str)
    def on_log(self, msg: str):
        self.log.appendPlainText(msg)
        self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    @QtCore.Slot(bool)
    def enable_controls(self, live_running: bool):
        self.start_btn.setEnabled(not live_running)
        self.stop_btn.setEnabled(live_running)
        self.symbols_edit.setEnabled(not live_running)
        self.dry_chk.setEnabled(not live_running)

    def _logger(self, s: str):
        # se puede emitir signals desde threads (Qt encola)
        self.log_signal.emit(s)

    # ---------- Start/Stop Live ----------
    def on_start(self):
        # Actualizar envs en runtime (alcance de proceso)
        os.environ["SYMBOLS"] = self.symbols_edit.text().strip() or "MNQ,ES"
        os.environ["DRY_RUN"] = "true" if self.dry_chk.isChecked() else "false"

        if self._live_thread and self._live_thread.is_alive():
            return

        self._stop_event = threading.Event()
        self._live_thread = threading.Thread(
            target=run_live_multi,
            kwargs={"stop_event": self._stop_event, "logger": self._logger},
            daemon=True,
        )
        self._live_thread.start()
        self.enable_controls_signal.emit(True)
        self.log_signal.emit("Live iniciado...")

    def on_stop(self):
        if self._stop_event:
            self._stop_event.set()
        self.enable_controls_signal.emit(False)
        self.log_signal.emit("Solicitud de stop enviada (esperando salida del loop)...")

    # ---------- PRACTICE Market ----------
    def on_send_practice(self, symbol: str, qty: int):
        # correr en thread para no congelar UI
        th = threading.Thread(target=self._send_practice_worker, args=(symbol, qty), daemon=True)
        th.start()

    def _send_practice_worker(self, symbol: str, qty: int):
        try:
            self._logger(f"[PRACTICE] Preparando orden {symbol} x{qty}")
            px = ProjectXClient(); px.login_with_key()

            # elegir cuenta practice por filtro
            prefer = self.acc_filter.text().strip().lower() or "practice"
            accounts = px.search_accounts(only_active=True)
            if not isinstance(accounts, list):
                accounts = accounts.get("accounts", [])
            acct = None
            for a in accounts:
                if a.get("canTrade") and prefer in (a.get("name","").lower()):
                    acct = a; break
            if not acct:
                for a in accounts:
                    if a.get("canTrade"): acct = a; break
            if not acct:
                raise RuntimeError("No hay cuentas canTrade.")

            account_id = acct["id"]
            live_flag = os.getenv("LIVE_SUBSCRIPTION", "true").lower() == "true"

            # contrato activo
            cdata = px.search_contracts(symbol, live=live_flag)
            contracts = cdata if isinstance(cdata, list) else cdata.get("contracts", [])
            if not contracts: raise RuntimeError(f"Sin contratos para '{symbol}'")
            active = [c for c in contracts if c.get("activeContract")] or contracts
            contract_id = active[0]["id"]

            # enviar BUY market (0)
            tag = f"GUI_PRACTICE_{symbol}_{uuid.uuid4().hex[:8]}"
            placed = px.place_order(
                account_id=account_id,
                contract_id=contract_id,
                side=0,
                size=qty,
                order_type=2,
                customTag=tag
            )
            self._logger(f"[PRACTICE][{symbol}] Enviada Market BUY (orderId={placed.get('orderId')})")

            # opcional flatten
            if self.auto_flatten.isChecked():
                self._logger(f"[PRACTICE][{symbol}] Flatten inmediato...")
                px.place_order(
                    account_id=account_id,
                    contract_id=contract_id,
                    side=1,       # vender para cerrar el BUY
                    size=qty,
                    order_type=2,
                    customTag=f"{tag}_FLATTEN"
                )
                self._logger(f"[PRACTICE][{symbol}] Flatten enviado.")

        except Exception as e:
            self._logger(f"[PRACTICE][ERR] {e}")

def run_app():
    app = QApplication.instance() or QApplication(sys.argv)
    w = MainWindow()
    w.show()
    sys.exit(app.exec())
