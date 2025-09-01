import sqlite3
import json
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, Optional, List

DB_PATH: Optional[Path] = None

def init_db(db_path: Path):
    """Inicializa la base de datos SQLite y crea tablas si no existen."""
    global DB_PATH
    DB_PATH = db_path

    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.cursor()
        cur.execute("""
        CREATE TABLE IF NOT EXISTS backtest_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT,
            finished_at TEXT,
            strategy TEXT,
            params_json TEXT,
            total_trades INTEGER,
            win_rate REAL,
            net_pnl REAL
        )
        """)
        cur.execute("""
        CREATE TABLE IF NOT EXISTS trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER,
            timestamp_entry TEXT,
            timestamp_exit TEXT,
            symbol TEXT,
            side TEXT,
            qty REAL,
            entry_price REAL,
            exit_price REAL,
            pnl REAL,
            strategy TEXT,
            FOREIGN KEY(run_id) REFERENCES backtest_runs(id)
        )
        """)
        conn.commit()

def _require_db():
    if DB_PATH is None:
        raise RuntimeError("DB no inicializada. Llamá init_db primero.")

def insert_run(run: Dict[str, Any]) -> int:
    """Inserta un backtest_run y devuelve run_id."""
    _require_db()
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.cursor()
        cur.execute("""
        INSERT INTO backtest_runs (started_at, finished_at, strategy, params_json, total_trades, win_rate, net_pnl)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            run.get("started_at"),
            run.get("finished_at"),
            run.get("strategy"),
            json.dumps(run.get("params", {}), ensure_ascii=False),
            run.get("total_trades", 0),
            run.get("win_rate", 0.0),
            run.get("net_pnl", 0.0),
        ))
        conn.commit()
        return cur.lastrowid

def insert_trade(run_id: int, trade: Dict[str, Any]) -> int:
    """Inserta una operación asociada a un run."""
    _require_db()
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.cursor()
        cur.execute("""
        INSERT INTO trades (run_id, timestamp_entry, timestamp_exit, symbol, side, qty, entry_price, exit_price, pnl, strategy)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            run_id,
            trade.get("timestamp_entry"),
            trade.get("timestamp_exit"),
            trade.get("symbol"),
            trade.get("side"),
            trade.get("qty", 1),
            trade.get("entry_price"),
            trade.get("exit_price"),
            trade.get("pnl"),
            trade.get("strategy"),
        ))
        conn.commit()
        return cur.lastrowid

def fetch_trades_by_run(run_id: int) -> List[Dict[str, Any]]:
    _require_db()
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.cursor()
        cur.execute("""
        SELECT timestamp_entry, timestamp_exit, symbol, side, qty, entry_price, exit_price, pnl, strategy
        FROM trades WHERE run_id = ?
        """, (run_id,))
        rows = cur.fetchall()
        keys = ["timestamp_entry","timestamp_exit","symbol","side","qty","entry_price","exit_price","pnl","strategy"]
        return [dict(zip(keys, r)) for r in rows]
