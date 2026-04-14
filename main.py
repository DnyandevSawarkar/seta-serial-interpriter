"""
============================================================
Industrial Serial Monitoring System
============================================================
Stack: Python 3.10+ | PySide6 | PySerial | SQLite | Pandas | Matplotlib
Usage: python main.py
============================================================
"""

import sys
import re
import sqlite3
import threading
import json
import os
from datetime import datetime
from pathlib import Path

import serial
import serial.tools.list_ports
import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure

from PySide6.QtCore import (
    Qt, QThread, Signal, QTimer, QDateTime, Slot
)
from PySide6.QtGui import QFont, QColor, QPalette
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QTabWidget,
    QVBoxLayout, QHBoxLayout, QGridLayout, QGroupBox,
    QLabel, QPushButton, QComboBox, QLineEdit, QPlainTextEdit,
    QDateTimeEdit, QTableWidget, QTableWidgetItem, QHeaderView,
    QFileDialog, QMessageBox, QSplitter, QStatusBar,
    QProgressBar, QFrame, QScrollArea, QSizePolicy
)

# ─── Constants ────────────────────────────────────────────────
APP_TITLE   = "Industrial Serial Monitoring System"
DB_PATH     = "sensor_data.db"
CONFIG_PATH = "config.json"
DEVICE_NAMES = list("ABCDEFGH")
BAUD_RATES  = [9600, 19200, 38400, 57600, 115200, 230400]

# ══════════════════════════════════════════════════════════════
# DATABASE MANAGER
# ══════════════════════════════════════════════════════════════
class DatabaseManager:
    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path
        self._lock = threading.Lock()
        self._init_db()

    def _get_conn(self):
        conn = sqlite3.connect(self.db_path, detect_types=sqlite3.PARSE_DECLTYPES)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        with self._lock:
            conn = self._get_conn()
            conn.execute("""
                CREATE TABLE IF NOT EXISTS readings (
                    id        INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                    type      TEXT,
                    device_a  REAL, device_b REAL, device_c REAL, device_d REAL,
                    device_e  REAL, device_f REAL, device_g REAL, device_h REAL
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_timestamp ON readings(timestamp)"
            )
            conn.commit()
            conn.close()

    def insert_reading(self, msg_type: str, values: list[float]):
        with self._lock:
            conn = self._get_conn()
            conn.execute("""
                INSERT INTO readings
                    (type, device_a, device_b, device_c, device_d,
                           device_e, device_f, device_g, device_h)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, [msg_type] + values)
            conn.commit()
            conn.close()

    def query_readings(self, msg_type: str, from_dt: str, to_dt: str) -> pd.DataFrame:
        with self._lock:
            conn = self._get_conn()
            df = pd.read_sql_query("""
                SELECT timestamp, device_a, device_b, device_c, device_d,
                       device_e, device_f, device_g, device_h
                FROM readings
                WHERE type = ? AND timestamp BETWEEN ? AND ?
                ORDER BY timestamp ASC
            """, conn, params=[msg_type, from_dt, to_dt])
            conn.close()
        return df

    def get_earliest_timestamp(self) -> str | None:
        with self._lock:
            conn = self._get_conn()
            row = conn.execute("SELECT MIN(timestamp) FROM readings").fetchone()
            conn.close()
        return row[0] if row else None

    def get_row_count(self) -> int:
        with self._lock:
            conn = self._get_conn()
            count = conn.execute("SELECT COUNT(*) FROM readings").fetchone()[0]
            conn.close()
        return count


# ══════════════════════════════════════════════════════════════
# MESSAGE PARSER
# ══════════════════════════════════════════════════════════════
class MessageParser:
    """Parse S-BL1 protocol messages. Handles fragmented streams."""

    MSG_PATTERN = re.compile(r'S-BL1-([DV]):(\d{3},\d{3},\d{3},\d{3},\d{3},\d{3},\d{3},\d{3})ZE')

    def __init__(self):
        self._buffer = ""

    def feed(self, data: str) -> list[dict]:
        """Feed raw data; returns list of parsed messages."""
        self._buffer += data
        results = []

        while "ZE" in self._buffer:
            end_idx = self._buffer.index("ZE") + 2
            candidate = self._buffer[:end_idx]
            self._buffer = self._buffer[end_idx:]

            parsed = self._parse_message(candidate)
            if parsed:
                results.append(parsed)

        # Prevent buffer bloat (keep last 512 chars max)
        if len(self._buffer) > 512:
            self._buffer = self._buffer[-512:]

        return results

    def _parse_message(self, raw: str) -> dict | None:
        m = self.MSG_PATTERN.search(raw)
        if not m:
            return None
        try:
            msg_type = m.group(1)   # 'D' or 'V'
            raw_vals = m.group(2).split(",")
            if len(raw_vals) != 8:
                return None
            values = [int(v) / 10.0 for v in raw_vals]
            return {"type": msg_type, "values": values, "raw": raw.strip()}
        except (ValueError, AttributeError):
            return None


# ══════════════════════════════════════════════════════════════
# SERIAL WORKER (QThread)
# ══════════════════════════════════════════════════════════════
class SerialWorker(QThread):
    data_received = Signal(dict)      # Emits parsed message dict
    raw_received  = Signal(str)       # Emits raw string for log
    error_occurred = Signal(str)      # Emits error string
    connected      = Signal()
    disconnected   = Signal()

    def __init__(self):
        super().__init__()
        self._port   = ""
        self._baud   = 115200
        self._running = False
        self._serial: serial.Serial | None = None
        self._parser = MessageParser()

    def configure(self, port: str, baud: int):
        self._port = port
        self._baud = baud

    def run(self):
        self._running = True
        reconnect_delay = 2  # seconds

        while self._running:
            try:
                self._serial = serial.Serial(
                    self._port, self._baud,
                    timeout=1,
                    write_timeout=2
                )
                self.connected.emit()

                while self._running:
                    try:
                        line = self._serial.readline().decode("ascii", errors="replace")
                        if not line:
                            continue
                        self.raw_received.emit(line.strip())

                        # Skip comment lines from ESP32
                        if line.startswith("#"):
                            continue

                        messages = self._parser.feed(line)
                        for msg in messages:
                            self.data_received.emit(msg)

                    except serial.SerialTimeoutException:
                        continue
                    except serial.SerialException as e:
                        self.error_occurred.emit(f"Read error: {e}")
                        break

            except serial.SerialException as e:
                self.error_occurred.emit(f"Connection failed: {e}")
                self.disconnected.emit()

            if self._running:
                self.msleep(reconnect_delay * 1000)

        self._close()

    def write(self, data: str):
        if self._serial and self._serial.is_open:
            try:
                self._serial.write((data + "\r\n").encode("ascii"))
            except serial.SerialException as e:
                self.error_occurred.emit(f"Write error: {e}")

    def stop(self):
        self._running = False
        self._close()

    def _close(self):
        if self._serial:
            try:
                self._serial.close()
            except Exception:
                pass
            self._serial = None
        self.disconnected.emit()


# ══════════════════════════════════════════════════════════════
# CONFIG MANAGER
# ══════════════════════════════════════════════════════════════
class ConfigManager:
    def __init__(self, path: str = CONFIG_PATH):
        self._path = path
        self._data = self._load()

    def _load(self) -> dict:
        try:
            with open(self._path) as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def save(self):
        with open(self._path, "w") as f:
            json.dump(self._data, f, indent=2)

    def get(self, key, default=None):
        return self._data.get(key, default)

    def set(self, key, value):
        self._data[key] = value
        self.save()


# ══════════════════════════════════════════════════════════════
# VALUE DISPLAY WIDGET (small card per device)
# ══════════════════════════════════════════════════════════════
class DeviceCard(QFrame):
    def __init__(self, label: str, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setMinimumWidth(90)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(2)

        self._label = QLabel(f"Device {label}")
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._label.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))

        self._value = QLabel("–")
        self._value.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._value.setFont(QFont("Consolas", 14, QFont.Weight.Bold))

        layout.addWidget(self._label)
        layout.addWidget(self._value)

    def set_value(self, val: float, unit: str = ""):
        self._value.setText(f"{val:.1f}{unit}")

    def set_stale(self):
        self._value.setText("–")
        self.setStyleSheet("background: #2a2a2a;")

    def highlight(self, color: str = "#1e3a1e"):
        self.setStyleSheet(f"background: {color}; border-radius: 4px;")


# ══════════════════════════════════════════════════════════════
# TAB 1: LIVE DATA FEED
# ══════════════════════════════════════════════════════════════
class LiveTab(QWidget):
    gsm_command = Signal(str)  # Forward to serial worker

    def __init__(self, db: DatabaseManager, config: ConfigManager):
        super().__init__()
        self._db = db
        self._config = config
        self._worker: SerialWorker | None = None
        self._connected = False
        self._disp_cards: list[DeviceCard] = []
        self._volt_cards: list[DeviceCard] = []
        self._build_ui()

    def _build_ui(self):
        root = QHBoxLayout(self)

        # ── Left panel ──
        left = QVBoxLayout()
        left.setSpacing(8)

        # Connection group
        conn_grp = QGroupBox("Connection")
        cg = QGridLayout(conn_grp)

        self._port_combo = QComboBox()
        self._baud_combo = QComboBox()
        for b in BAUD_RATES:
            self._baud_combo.addItem(str(b))
        self._baud_combo.setCurrentText("115200")

        self._refresh_btn = QPushButton("⟳ Refresh")
        self._start_btn   = QPushButton("▶ Start")
        self._stop_btn    = QPushButton("■ Stop")
        self._stop_btn.setEnabled(False)

        self._status_lbl = QLabel("🔴 Disconnected")
        self._status_lbl.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))

        self._ts_lbl = QLabel("Last update: –")
        self._ts_lbl.setFont(QFont("Segoe UI", 8))

        cg.addWidget(QLabel("COM Port:"), 0, 0)
        cg.addWidget(self._port_combo, 0, 1)
        cg.addWidget(self._refresh_btn, 0, 2)
        cg.addWidget(QLabel("Baud Rate:"), 1, 0)
        cg.addWidget(self._baud_combo, 1, 1, 1, 2)
        cg.addWidget(self._start_btn, 2, 0, 1, 2)
        cg.addWidget(self._stop_btn, 2, 2)
        cg.addWidget(self._status_lbl, 3, 0, 1, 3)
        cg.addWidget(self._ts_lbl, 4, 0, 1, 3)

        left.addWidget(conn_grp)

        # GSM Config
        gsm_grp = QGroupBox("GSM Configuration")
        gg = QHBoxLayout(gsm_grp)
        self._gsm_input = QLineEdit()
        self._gsm_input.setPlaceholderText("Phone number…")
        self._gsm_input.setText(self._config.get("gsm_number", ""))
        self._gsm_send_btn = QPushButton("Send")
        self._gsm_send_btn.setEnabled(False)
        gg.addWidget(self._gsm_input)
        gg.addWidget(self._gsm_send_btn)
        left.addWidget(gsm_grp)

        # Displacement
        disp_grp = QGroupBox("Displacement (mm)")
        dg = QGridLayout(disp_grp)
        for i, name in enumerate(DEVICE_NAMES):
            card = DeviceCard(name)
            self._disp_cards.append(card)
            dg.addWidget(card, i // 4, i % 4)
        left.addWidget(disp_grp)

        # Voltage
        volt_grp = QGroupBox("Battery Voltage (V)")
        vg = QGridLayout(volt_grp)
        for i, name in enumerate(DEVICE_NAMES):
            card = DeviceCard(name)
            self._volt_cards.append(card)
            vg.addWidget(card, i // 4, i % 4)
        left.addWidget(volt_grp)
        left.addStretch()

        # ── Right panel: log ──
        log_grp = QGroupBox("Message Log")
        lg = QVBoxLayout(log_grp)
        self._log = QPlainTextEdit()
        self._log.setReadOnly(True)
        self._log.setFont(QFont("Consolas", 8))
        self._log.setMaximumBlockCount(500)
        self._clear_btn = QPushButton("Clear Log")
        lg.addWidget(self._log)
        lg.addWidget(self._clear_btn)

        # ── Assemble ──
        left_widget = QWidget()
        left_widget.setLayout(left)
        left_widget.setMaximumWidth(520)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(left_widget)
        splitter.addWidget(log_grp)
        splitter.setStretchFactor(1, 1)
        root.addWidget(splitter)

        # ── Connections ──
        self._refresh_btn.clicked.connect(self._refresh_ports)
        self._start_btn.clicked.connect(self._start)
        self._stop_btn.clicked.connect(self._stop)
        self._gsm_send_btn.clicked.connect(self._send_gsm)
        self._clear_btn.clicked.connect(self._log.clear)

        self._refresh_ports()

    def _refresh_ports(self):
        self._port_combo.clear()
        ports = [p.device for p in serial.tools.list_ports.comports()]
        if ports:
            self._port_combo.addItems(ports)
            saved = self._config.get("com_port", "")
            if saved in ports:
                self._port_combo.setCurrentText(saved)
        else:
            self._port_combo.addItem("No ports found")

    def _start(self):
        port = self._port_combo.currentText()
        if not port or port == "No ports found":
            QMessageBox.warning(self, "Error", "No valid COM port selected.")
            return

        baud = int(self._baud_combo.currentText())
        self._config.set("com_port", port)

        self._worker = SerialWorker()
        self._worker.configure(port, baud)
        self._worker.data_received.connect(self._on_data)
        self._worker.raw_received.connect(self._on_raw)
        self._worker.error_occurred.connect(self._on_error)
        self._worker.connected.connect(self._on_connected)
        self._worker.disconnected.connect(self._on_disconnected)
        self._worker.start()

        self._start_btn.setEnabled(False)
        self._stop_btn.setEnabled(True)
        self._port_combo.setEnabled(False)
        self._baud_combo.setEnabled(False)

    def _stop(self):
        if self._worker:
            self._worker.stop()
            self._worker.wait(3000)
            self._worker = None
        self._start_btn.setEnabled(True)
        self._stop_btn.setEnabled(False)
        self._port_combo.setEnabled(True)
        self._baud_combo.setEnabled(True)
        self._gsm_send_btn.setEnabled(False)

    def _send_gsm(self):
        number = self._gsm_input.text().strip()
        if not number.isdigit() or len(number) < 7:
            QMessageBox.warning(self, "Invalid", "Enter a valid phone number (digits only).")
            return
        cmd = f"NS1:{number}"
        if self._worker:
            self._worker.write(cmd)
        self._log_msg(f"[SENT] {cmd}", color="#88aaff")
        self._config.set("gsm_number", number)

    @Slot(dict)
    def _on_data(self, msg: dict):
        values = msg["values"]
        unit = "mm" if msg["type"] == "D" else "V"
        cards = self._disp_cards if msg["type"] == "D" else self._volt_cards

        for i, card in enumerate(cards):
            card.set_value(values[i], unit)
            card.highlight("#1a3a1a")

        self._db.insert_reading(msg["type"], values)
        ts = datetime.now().strftime("%H:%M:%S")
        self._ts_lbl.setText(f"Last update: {ts}")

    @Slot(str)
    def _on_raw(self, line: str):
        color = "#aaaaaa" if line.startswith("#") else "#ccffcc"
        self._log_msg(line, color=color)

    @Slot(str)
    def _on_error(self, err: str):
        self._log_msg(f"[ERROR] {err}", color="#ff8888")

    @Slot()
    def _on_connected(self):
        self._connected = True
        self._status_lbl.setText("🟢 Connected")
        self._gsm_send_btn.setEnabled(True)
        self._log_msg("[INFO] Serial port connected", color="#88ff88")

    @Slot()
    def _on_disconnected(self):
        self._connected = False
        self._status_lbl.setText("🔴 Disconnected")
        self._gsm_send_btn.setEnabled(False)
        for c in self._disp_cards + self._volt_cards:
            c.set_stale()

    def _log_msg(self, text: str, color: str = "#dddddd"):
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        # Escape HTML special chars in the message text
        safe = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        self._log.appendHtml(f'<span style="color:{color}">[{ts}] {safe}</span>')

    def get_worker(self) -> SerialWorker | None:
        return self._worker


# ══════════════════════════════════════════════════════════════
# TAB 2: HISTORY
# ══════════════════════════════════════════════════════════════
class HistoryTab(QWidget):
    def __init__(self, db: DatabaseManager):
        super().__init__()
        self._db = db
        self._df: pd.DataFrame | None = None
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)

        # ── Controls ──
        ctrl_grp = QGroupBox("Query")
        cg = QGridLayout(ctrl_grp)

        self._param_combo = QComboBox()
        self._param_combo.addItems(["Displacement", "Voltage"])

        now = QDateTime.currentDateTime()
        self._from_dt = QDateTimeEdit(now.addDays(-1))
        self._to_dt   = QDateTimeEdit(now)
        for w in (self._from_dt, self._to_dt):
            w.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
            w.setCalendarPopup(True)

        self._search_btn = QPushButton("🔍 Search")
        self._export_csv_btn  = QPushButton("📄 Export CSV")
        self._export_xlsx_btn = QPushButton("📊 Export Excel")
        self._export_csv_btn.setEnabled(False)
        self._export_xlsx_btn.setEnabled(False)

        self._row_count_lbl = QLabel("Rows: –")

        cg.addWidget(QLabel("Parameter:"), 0, 0)
        cg.addWidget(self._param_combo, 0, 1)
        cg.addWidget(QLabel("From:"), 1, 0)
        cg.addWidget(self._from_dt, 1, 1)
        cg.addWidget(QLabel("To:"), 2, 0)
        cg.addWidget(self._to_dt, 2, 1)
        cg.addWidget(self._search_btn, 0, 2, 3, 1)
        cg.addWidget(self._export_csv_btn, 0, 3)
        cg.addWidget(self._export_xlsx_btn, 1, 3)
        cg.addWidget(self._row_count_lbl, 2, 3)
        root.addWidget(ctrl_grp)

        # ── Table ──
        self._table = QTableWidget()
        self._table.setColumnCount(9)
        headers = ["Timestamp"] + [f"Device {n}" for n in DEVICE_NAMES]
        self._table.setHorizontalHeaderLabels(headers)
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._table.setAlternatingRowColors(True)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        root.addWidget(self._table)

        # ── Wiring ──
        self._search_btn.clicked.connect(self._search)
        self._export_csv_btn.clicked.connect(self._export_csv)
        self._export_xlsx_btn.clicked.connect(self._export_excel)

    def on_tab_shown(self):
        """Called when tab is activated. Auto-populate date range."""
        earliest = self._db.get_earliest_timestamp()
        if earliest:
            dt = QDateTime.fromString(earliest[:19], "yyyy-MM-dd HH:mm:ss")
            self._from_dt.setDateTime(dt)
        self._to_dt.setDateTime(QDateTime.currentDateTime())
        self._search()

    def _search(self):
        msg_type = "D" if self._param_combo.currentIndex() == 0 else "V"
        from_s = self._from_dt.dateTime().toString("yyyy-MM-dd HH:mm:ss")
        to_s   = self._to_dt.dateTime().toString("yyyy-MM-dd HH:mm:ss")

        # Warn on very large ranges
        days = self._from_dt.dateTime().daysTo(self._to_dt.dateTime())
        if days > 30:
            reply = QMessageBox.question(
                self, "Large Range",
                f"Querying {days} days may take a while. Continue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        self._df = self._db.query_readings(msg_type, from_s, to_s)
        self._populate_table()

    def _populate_table(self):
        if self._df is None or self._df.empty:
            self._table.setRowCount(0)
            self._row_count_lbl.setText("Rows: 0 — No data")
            self._export_csv_btn.setEnabled(False)
            self._export_xlsx_btn.setEnabled(False)
            QMessageBox.information(self, "No Data", "No historical data available for this query.")
            return

        df = self._df
        self._table.setRowCount(len(df))
        cols = ["timestamp", "device_a", "device_b", "device_c", "device_d",
                "device_e", "device_f", "device_g", "device_h"]

        for row_idx, row in df.iterrows():
            for col_idx, col in enumerate(cols):
                val = str(row[col]) if col == "timestamp" else f"{row[col]:.1f}"
                item = QTableWidgetItem(val)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._table.setItem(row_idx, col_idx, item)

        self._row_count_lbl.setText(f"Rows: {len(df)}")
        self._export_csv_btn.setEnabled(True)
        self._export_xlsx_btn.setEnabled(True)

    def _export_csv(self):
        if self._df is None or self._df.empty:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export CSV", "export.csv", "CSV Files (*.csv)")
        if path:
            self._df.to_csv(path, index=False)
            QMessageBox.information(self, "Exported", f"CSV saved to:\n{path}")

    def _export_excel(self):
        if self._df is None or self._df.empty:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export Excel", "export.xlsx", "Excel Files (*.xlsx)")
        if path:
            self._df.to_excel(path, index=False)
            QMessageBox.information(self, "Exported", f"Excel saved to:\n{path}")


# ══════════════════════════════════════════════════════════════
# TAB 3: GRAPH
# ══════════════════════════════════════════════════════════════
class GraphTab(QWidget):
    def __init__(self, db: DatabaseManager):
        super().__init__()
        self._db = db
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)

        # ── Controls ──
        ctrl_grp = QGroupBox("Graph Controls")
        cg = QGridLayout(ctrl_grp)

        self._param_combo = QComboBox()
        self._param_combo.addItems(["Displacement", "Voltage"])

        self._device_combo = QComboBox()
        self._device_combo.addItems([f"Device {n}" for n in DEVICE_NAMES])

        now = QDateTime.currentDateTime()
        self._from_dt = QDateTimeEdit(now.addDays(-1))
        self._to_dt   = QDateTimeEdit(now)
        for w in (self._from_dt, self._to_dt):
            w.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
            w.setCalendarPopup(True)

        self._plot_btn = QPushButton("📈 Plot")
        self._export_png_btn = QPushButton("🖼 Export PNG")
        self._export_pdf_btn = QPushButton("📑 Export PDF")
        self._export_png_btn.setEnabled(False)
        self._export_pdf_btn.setEnabled(False)

        cg.addWidget(QLabel("Parameter:"), 0, 0)
        cg.addWidget(self._param_combo, 0, 1)
        cg.addWidget(QLabel("Device:"), 1, 0)
        cg.addWidget(self._device_combo, 1, 1)
        cg.addWidget(QLabel("From:"), 2, 0)
        cg.addWidget(self._from_dt, 2, 1)
        cg.addWidget(QLabel("To:"), 3, 0)
        cg.addWidget(self._to_dt, 3, 1)
        cg.addWidget(self._plot_btn, 0, 2, 2, 1)
        cg.addWidget(self._export_png_btn, 2, 2)
        cg.addWidget(self._export_pdf_btn, 3, 2)
        root.addWidget(ctrl_grp)

        # ── Matplotlib Canvas ──
        self._fig = Figure(figsize=(8, 4), dpi=100)
        self._fig.patch.set_facecolor("#1e1e1e")
        self._ax = self._fig.add_subplot(111)
        self._canvas = FigureCanvas(self._fig)
        self._canvas.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding
        )
        root.addWidget(self._canvas)

        self._plot_btn.clicked.connect(self._plot)
        self._export_png_btn.clicked.connect(lambda: self._export_graph("png"))
        self._export_pdf_btn.clicked.connect(lambda: self._export_graph("pdf"))

        self._style_axes()

    def _style_axes(self):
        self._ax.set_facecolor("#1e1e1e")
        for spine in self._ax.spines.values():
            spine.set_color("#555555")
        self._ax.tick_params(colors="#aaaaaa")
        self._ax.xaxis.label.set_color("#aaaaaa")
        self._ax.yaxis.label.set_color("#aaaaaa")
        self._ax.title.set_color("#eeeeee")

    def on_tab_shown(self):
        earliest = self._db.get_earliest_timestamp()
        if earliest:
            dt = QDateTime.fromString(earliest[:19], "yyyy-MM-dd HH:mm:ss")
            self._from_dt.setDateTime(dt)
        self._to_dt.setDateTime(QDateTime.currentDateTime())
        self._plot()

    def _plot(self):
        msg_type = "D" if self._param_combo.currentIndex() == 0 else "V"
        device_idx = self._device_combo.currentIndex()
        device_col = f"device_{DEVICE_NAMES[device_idx].lower()}"
        device_name = DEVICE_NAMES[device_idx]
        unit = "mm" if msg_type == "D" else "V"
        param_label = "Displacement" if msg_type == "D" else "Battery Voltage"

        from_s = self._from_dt.dateTime().toString("yyyy-MM-dd HH:mm:ss")
        to_s   = self._to_dt.dateTime().toString("yyyy-MM-dd HH:mm:ss")

        df = self._db.query_readings(msg_type, from_s, to_s)

        self._ax.clear()
        self._style_axes()

        if df.empty:
            self._ax.text(0.5, 0.5, "No historical data available",
                          ha="center", va="center", transform=self._ax.transAxes,
                          color="#888888", fontsize=12)
            self._canvas.draw()
            self._export_png_btn.setEnabled(False)
            self._export_pdf_btn.setEnabled(False)
            return

        timestamps = pd.to_datetime(df["timestamp"])
        values = df[device_col]

        self._ax.plot(timestamps, values, color="#00cc88", linewidth=1.2,
                      marker=".", markersize=2, markerfacecolor="#00ffaa")
        self._ax.fill_between(timestamps, values, alpha=0.15, color="#00cc88")

        self._ax.set_xlabel("Time", color="#aaaaaa")
        self._ax.set_ylabel(f"{param_label} ({unit})", color="#aaaaaa")
        self._ax.set_title(f"Device {device_name} — {param_label}", color="#eeeeee")
        self._ax.grid(True, linestyle="--", alpha=0.3, color="#555555")

        # Smart date formatting
        self._fig.autofmt_xdate()
        locator = mdates.AutoDateLocator()
        formatter = mdates.ConciseDateFormatter(locator)
        self._ax.xaxis.set_major_locator(locator)
        self._ax.xaxis.set_major_formatter(formatter)

        self._fig.tight_layout()
        self._canvas.draw()
        self._export_png_btn.setEnabled(True)
        self._export_pdf_btn.setEnabled(True)

    def _export_graph(self, fmt: str):
        ext = fmt.upper()
        path, _ = QFileDialog.getSaveFileName(
            self, f"Export {ext}", f"graph.{fmt}", f"{ext} Files (*.{fmt})"
        )
        if path:
            self._fig.savefig(path, dpi=150, bbox_inches="tight",
                              facecolor="#1e1e1e")
            QMessageBox.information(self, "Exported", f"Graph saved to:\n{path}")


# ══════════════════════════════════════════════════════════════
# MAIN WINDOW
# ══════════════════════════════════════════════════════════════
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self._db     = DatabaseManager()
        self._config = ConfigManager()
        self.setWindowTitle(APP_TITLE)
        self.resize(1100, 700)
        self._build_ui()

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(4, 4, 4, 4)

        self._tabs = QTabWidget()
        self._live_tab    = LiveTab(self._db, self._config)
        self._history_tab = HistoryTab(self._db)
        self._graph_tab   = GraphTab(self._db)

        self._tabs.addTab(self._live_tab,    "📊 Live Data Feed")
        self._tabs.addTab(self._history_tab, "📜 History")
        self._tabs.addTab(self._graph_tab,   "📈 Graph")
        self._tabs.currentChanged.connect(self._on_tab_changed)

        layout.addWidget(self._tabs)

        # Status bar
        self._status_bar = QStatusBar()
        self.setStatusBar(self._status_bar)
        self._db_label = QLabel(f"DB: {DB_PATH}")
        self._status_bar.addPermanentWidget(self._db_label)

        # Refresh DB label every 5s
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._update_status)
        self._timer.start(5000)

    def _on_tab_changed(self, idx: int):
        if idx == 1:
            self._history_tab.on_tab_shown()
        elif idx == 2:
            self._graph_tab.on_tab_shown()

    def _update_status(self):
        count = self._db.get_row_count()
        self._db_label.setText(f"DB: {DB_PATH}  |  Rows: {count:,}")

    def closeEvent(self, event):
        worker = self._live_tab.get_worker()
        if worker:
            worker.stop()
            worker.wait(2000)
        event.accept()


# ══════════════════════════════════════════════════════════════
# DARK THEME
# ══════════════════════════════════════════════════════════════
def apply_dark_theme(app: QApplication):
    app.setStyle("Fusion")
    palette = QPalette()
    dark  = QColor(30, 30, 30)
    mid   = QColor(45, 45, 45)
    light = QColor(220, 220, 220)
    blue  = QColor(42, 130, 218)

    palette.setColor(QPalette.ColorRole.Window, dark)
    palette.setColor(QPalette.ColorRole.WindowText, light)
    palette.setColor(QPalette.ColorRole.Base, QColor(18, 18, 18))
    palette.setColor(QPalette.ColorRole.AlternateBase, mid)
    palette.setColor(QPalette.ColorRole.ToolTipBase, dark)
    palette.setColor(QPalette.ColorRole.ToolTipText, light)
    palette.setColor(QPalette.ColorRole.Text, light)
    palette.setColor(QPalette.ColorRole.Button, mid)
    palette.setColor(QPalette.ColorRole.ButtonText, light)
    palette.setColor(QPalette.ColorRole.BrightText, QColor(255, 80, 80))
    palette.setColor(QPalette.ColorRole.Link, blue)
    palette.setColor(QPalette.ColorRole.Highlight, blue)
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(0, 0, 0))
    app.setPalette(palette)


# ══════════════════════════════════════════════════════════════
# ENTRY POINT
# ══════════════════════════════════════════════════════════════
def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_TITLE)
    apply_dark_theme(app)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()