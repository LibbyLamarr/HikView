"""
Main Application Window for HikView — Lightweight iVMS-4200 Replacement
for HiLook by Hikvision NVR-104H-D/4P and IP Cameras.
Supports loading any active camera channel into any view slot, combined Layout dropdown
(Single, Quad, Focus) with automatic position swapping in 1+3 Focus mode,
per-tile Snapshot & Digital Zoom icons, vector toolbar icons, and pure black empty views.
"""

import ctypes
import logging
import math
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple
import cv2
from PyQt6.QtCore import Qt, QTimer, QPointF, QRectF, QSize, QEvent
from PyQt6.QtGui import (
    QImage,
    QKeySequence,
    QShortcut,
    QIcon,
    QPixmap,
    QPainter,
    QColor,
    QFont,
    QPen,
)
from PyQt6.QtWidgets import (
    QApplication,
    QMainWindow,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QGridLayout,
    QPushButton,
    QLabel,
    QComboBox,
    QFrame,
    QMenu,
    QStatusBar,
    QMessageBox,
)

from .config import AppConfig, CameraChannelConfig
from .camera_tile import CameraTileWidget
from .custom_layout import MAX_GRID, CustomLayout, LayoutEditorDialog
from .logging_config import process_memory_mb
from .stream_worker import RTSPStreamWorker
from .settings_dialog import SettingsDialog
from .tv_mode import HEARTBEAT_SECONDS, RESTART_EXIT_CODE, beat, keep_display_on


def create_app_icon() -> QIcon:
    """Create a sleek custom vector-style icon for the window and taskbar."""
    ico_file = Path(__file__).resolve().parent.parent / "app_icon.ico"
    if ico_file.is_file():
        return QIcon(str(ico_file))

    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    painter.setBrush(QColor("#181d27"))
    painter.setPen(QColor("#e03e3e"))
    painter.drawRoundedRect(4, 4, 56, 56, 14, 14)

    painter.setBrush(QColor("#e03e3e"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(12, 16, 40, 10, 4, 4)

    font = QFont("Segoe UI", 16, QFont.Weight.Black)
    painter.setFont(font)
    painter.setPen(QColor("#ffffff"))
    painter.drawText(pix.rect().adjusted(0, 12, 0, 0), Qt.AlignmentFlag.AlignCenter, "HV")
    painter.end()
    return QIcon(pix)


def create_fullscreen_icon(color_hex: str = "#dce2ee") -> QIcon:
    """Draw a crisp 4-corner expand/fullscreen vector icon."""
    pix = QPixmap(24, 24)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color_hex), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)

    m = 4
    s = 5
    w = 24
    # Top-left corner
    painter.drawLine(m, m + s, m, m)
    painter.drawLine(m, m, m + s, m)
    # Top-right corner
    painter.drawLine(w - m - s, m, w - m, m)
    painter.drawLine(w - m, m, w - m, m + s)
    # Bottom-left corner
    painter.drawLine(m, w - m - s, m, w - m)
    painter.drawLine(m, w - m, m + s, w - m)
    # Bottom-right corner
    painter.drawLine(w - m - s, w - m, w - m, w - m)
    painter.drawLine(w - m, w - m - s, w - m, w - m)

    painter.end()
    return QIcon(pix)


def create_settings_icon(color_hex: str = "#dce2ee") -> QIcon:
    """Draw a crisp gear/cog vector icon for Settings."""
    pix = QPixmap(24, 24)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    c = QColor(color_hex)
    cx, cy = 12.0, 12.0

    # Draw 8 gear teeth around the outer ring
    pen_teeth = QPen(c, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    painter.setPen(pen_teeth)
    for i in range(8):
        angle = i * (math.pi / 4.0)
        x1 = cx + 6.2 * math.cos(angle)
        y1 = cy + 6.2 * math.sin(angle)
        x2 = cx + 8.6 * math.cos(angle)
        y2 = cy + 8.6 * math.sin(angle)
        painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))

    # Draw gear body ring and center hole
    painter.setBrush(QColor("#1e2433"))
    painter.setPen(QPen(c, 2.0))
    painter.drawEllipse(QPointF(cx, cy), 6.2, 6.2)

    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawEllipse(QPointF(cx, cy), 2.4, 2.4)

    painter.end()
    return QIcon(pix)


def create_layout_icon(color_hex: str = "#dce2ee") -> QIcon:
    """Draw a mixed-size grid vector icon for Custom Layouts."""
    pix = QPixmap(24, 24)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(color_hex), 1.8))
    painter.drawRoundedRect(QRectF(3, 4, 18, 16), 2, 2)
    painter.drawLine(QPointF(14, 4), QPointF(14, 20))
    painter.drawLine(QPointF(14, 12), QPointF(21, 12))
    painter.end()
    return QIcon(pix)


def create_power_icon(color_hex: str = "#ffffff") -> QIcon:
    """Draw a standard IEC power symbol (open top circle + vertical top bar)."""
    pix = QPixmap(24, 24)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    pen = QPen(QColor(color_hex), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)

    # Arc from 130 degrees to 410 degrees (in 1/16th degree units; 0 deg is 3 o'clock, 90 deg is 12 o'clock)
    arc_rect = QRectF(5.0, 5.5, 14.0, 14.0)
    start_angle = int(125 * 16)
    span_angle = int(290 * 16)
    painter.drawArc(arc_rect, start_angle, span_angle)

    # Vertical power stroke at top center
    painter.drawLine(QPointF(12.0, 3.5), QPointF(12.0, 11.5))

    painter.end()
    return QIcon(pix)


class MainWindow(QMainWindow):
    """Primary surveillance viewer window supporting flexible camera-to-slot assignment and dynamic layouts."""

    def __init__(self, config: AppConfig, tv_child: bool = False):
        super().__init__()
        self._tv_child = tv_child
        self.config = config
        self.setWindowTitle(f"HikView — {self.config.device_model} Live Viewer")
        self.setWindowIcon(create_app_icon())
        self.resize(1280, 780)
        self.setMinimumSize(860, 540)

        # Layout modes: 1 (1x1 Single), 4 (2x2 Quad), 13 (1+3 Focus), 6 (1+5 Focus), 9 (3x3 Grid), 16 (4x4 Grid)
        self.current_layout_mode: int = self.config.default_layout
        self.previous_layout_mode: int = 4
        self.selected_slot: int = 0
        self.is_streaming: bool = False

        self._normalize_slot_assignments()

        # Find initial selected_slot matching active_single_channel if present
        active_list = self._active_slot_list()
        if self.config.active_single_channel in active_list:
            self.selected_slot = active_list.index(self.config.active_single_channel)

        self.tiles: Dict[int, CameraTileWidget] = {}       # keyed by slot_index (0..15)
        self.workers: Dict[int, RTSPStreamWorker] = {}     # keyed by channel_id (1..16)
        self.manual_stream_override: Dict[int, str] = {}   # keyed by channel_id (1..16)

        self._apply_theme()
        self._build_ui()
        self._setup_shortcuts()
        self._sync_available_layouts_ui()
        self.set_layout_mode(self.current_layout_mode, self.selected_slot)
        self._apply_always_on_top()

        # Log CPU and memory use while streaming (first after 45 s, then every 5 minutes)
        self._usage_mark = (time.monotonic(), time.process_time())
        self._usage_timer = QTimer(self)
        self._usage_timer.timeout.connect(self._log_usage)
        self._usage_timer.start(45_000)

        self._upcoming: Dict[int, RTSPStreamWorker] = {}  # better/lower quality streams waiting for a picture
        self._retiring: List[RTSPStreamWorker] = []       # stopped threads that are still finishing

        # Replace a camera thread that hangs inside a driver or network call
        self._abandoned_workers: List[RTSPStreamWorker] = []
        self._watchdog_timer = QTimer(self)
        self._watchdog_timer.timeout.connect(self._check_workers)
        self._watchdog_timer.start(15_000)

        # Auto-connect on startup if enabled
        # (never with a missing password, for example after copying config.json to another PC: repeated
        # failed logins would lock the recorder account)
        if (self.config.auto_connect_on_startup or self.config.tv_mode) and self.config.nvr_password and (
            self.config.nvr_host or any(ch.use_custom_host or ch.custom_rtsp_url for ch in self.config.channels)
        ):
            QTimer.singleShot(350, self.start_all_streams)

        # Notify user if configuration was recovered from backup or if corruption occurred
        if getattr(self.config, "_recovered_from_backup", False):
            QTimer.singleShot(600, lambda: QMessageBox.information(
                self,
                "HikView — Configuration Recovered",
                "Your camera configuration was automatically recovered from the backup file.\n\n"
                "A previous shutdown or file corruption occurred, but your settings have been restored.",
            ))
        elif getattr(self.config, "_corruption_detected", False):
            QTimer.singleShot(600, lambda: QMessageBox.warning(
                self,
                "HikView — Configuration Reset",
                "HikView detected a corrupted configuration file.\n\n"
                "A valid backup could not be found, so factory defaults have been loaded.\n"
                "A copy of the damaged file was preserved in your AppData directory for safety.",
            ))

    # --- TV mode and watchdog ---

    GRID_FPS = 15  # drawing rate in multi-camera views; a maximized camera shows every frame
    HUNG_AFTER_SECONDS = 90
    MAX_ABANDONED_WORKERS = 6
    TV_IDLE_RETURN_SECONDS = 120
    TV_RESTART_AT = (4, 30)
    TV_MEMORY_LIMIT_MB = 1800

    def _check_workers(self):
        self._abandoned_workers = [w for w in self._abandoned_workers if not w.isFinished()]
        self._retiring = [w for w in self._retiring if not w.isFinished()]
        for cid, worker in list(self.workers.items()):
            if time.monotonic() - worker.last_loop_time < self.HUNG_AFTER_SECONDS:
                continue
            logging.error("CH%02d thread is not responding, replacing it", cid)
            self.workers.pop(cid)
            self._drop_upcoming(cid)
            self._retire(worker)
            self._retiring.remove(worker)
            self._abandoned_workers.append(worker)  # destroying a running QThread aborts the process
            ch_cfg = self._get_channel_config(cid)
            if ch_cfg is not None and ch_cfg.enabled:
                self._start_channel_worker(ch_cfg)
        if self._tv_child and len(self._abandoned_workers) >= self.MAX_ABANDONED_WORKERS:
            self._tv_restart("too many hung camera threads")

    def start_tv_mode(self):
        """Full screen, display kept on, hidden mouse, return to the grid, nightly restart."""
        keep_display_on(True)
        if not self.isFullScreen():
            self.toggle_fullscreen()
        self._tv_last_input = self._tv_started = time.monotonic()
        self._tv_home_layout = self.current_layout_mode if self.current_layout_mode != 1 else 4
        QApplication.instance().installEventFilter(self)
        self._tv_timer = QTimer(self)
        self._tv_timer.timeout.connect(self._tv_tick)
        self._tv_timer.start(HEARTBEAT_SECONDS * 1000)
        self._tv_tick()

    def eventFilter(self, obj, event):
        if event.type() in (
            QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress, QEvent.Type.Wheel,
            QEvent.Type.KeyPress, QEvent.Type.ShortcutOverride,  # shortcuts such as Esc never arrive as KeyPress
        ):
            self._tv_last_input = time.monotonic()
            if QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()
        return super().eventFilter(obj, event)

    def _tv_tick(self):
        beat()
        idle = time.monotonic() - self._tv_last_input
        if QApplication.activeModalWidget() is not None or QApplication.activePopupWidget() is not None:
            return
        if idle >= 5 and self.isFullScreen() and QApplication.overrideCursor() is None:
            QApplication.setOverrideCursor(Qt.CursorShape.BlankCursor)
        if self.current_layout_mode != 1:
            self._tv_home_layout = self.current_layout_mode
        if idle >= self.TV_IDLE_RETURN_SECONDS:
            if self.current_layout_mode == 1:
                self.set_layout_mode(self._tv_home_layout)
            if not self.isFullScreen():
                self.toggle_fullscreen()
        memory = process_memory_mb()
        if self._tv_child and memory > self.TV_MEMORY_LIMIT_MB:
            self._tv_restart(f"memory use reached {memory:.0f} MB")
            return
        now = datetime.now()
        if (
            self._tv_child
            and (now.hour, now.minute) == self.TV_RESTART_AT
            and time.monotonic() - self._tv_started > 3600
        ):
            self._tv_restart("nightly restart")

    def _tv_restart(self, reason: str):
        logging.info("TV mode: restarting (%s)", reason)
        self.close()
        QApplication.exit(RESTART_EXIT_CODE)

    def _log_usage(self):
        wall, cpu = time.monotonic(), time.process_time()
        wall0, cpu0 = self._usage_mark
        self._usage_mark = (wall, cpu)
        self._usage_timer.setInterval(60_000 if self._usage_timer.interval() == 45_000 else 300_000)
        if self.workers:
            percent = 100 * (cpu - cpu0) / max(0.1, wall - wall0) / (os.cpu_count() or 1)
            logging.info(
                "Usage: CPU %.1f%% of the whole machine, RAM %.0f MB, %d streams",
                percent, process_memory_mb(), len(self.workers),
            )

    def _is_focus_layout(self, mode: Optional[int] = None) -> bool:
        m = self.current_layout_mode if mode is None else mode
        return m in (13, 6)

    def _visible_slot_count_for_mode(self, mode: Optional[int] = None) -> int:
        m = self.current_layout_mode if mode is None else mode
        custom = self.config.get_custom_layout(m)
        if custom is not None:
            return len(custom.views)
        if m == 1:
            return 1
        elif m in (4, 13):
            return 4
        elif m == 6:
            return 6
        elif m == 9:
            return 9
        elif m == 16:
            return 16
        return 4

    def _active_slot_list(self) -> List[int]:
        """
        Return the slot-to-channel mapping list (length 16) for the current layout mode.
        - In Focus modes (1+3 or 1+5), returns `focus_slot_assignments` (so swapping in Focus never alters Grid order).
        - In Grid modes (2x2, 3x3, 4x4) or 1x1 Single mode, returns `slot_assignments` (or `focus_slot_assignments` if soloed from Focus).
        - In custom layouts (or when soloed from one), returns that layout's own camera list.
        """
        source_mode = self.previous_layout_mode if self.current_layout_mode == 1 else self.current_layout_mode
        custom = self.config.get_custom_layout(source_mode)
        if custom is not None:
            return custom.cameras
        if self._is_focus_layout(self.current_layout_mode):
            return self.config.focus_slot_assignments
        elif self.current_layout_mode == 1 and self._is_focus_layout(self.previous_layout_mode):
            return self.config.focus_slot_assignments
        return self.config.slot_assignments

    def _normalize_slot_assignments(self):
        """
        Ensure both `slot_assignments` and `focus_slot_assignments` have 16 entries,
        strip out any cameras that have been unchecked/disabled in Settings, and auto-populate newly enabled cameras.
        """
        enabled_ids = [ch.channel_id for ch in self.config.channels if ch.enabled]
        enabled_set = set(enabled_ids)

        if not self.config.slot_assignments:
            self.config.slot_assignments = (enabled_ids + [0] * 16)[:16]
        else:
            padded = (list(self.config.slot_assignments) + [0] * 16)[:16]
            cleaned = [cid if cid in enabled_set else 0 for cid in padded]
            # Ensure any newly added & enabled cameras that aren't in any slot get placed into open slots
            present = {cid for cid in cleaned if cid > 0}
            for cid in enabled_ids:
                if cid not in present:
                    for i in range(16):
                        if cleaned[i] == 0:
                            cleaned[i] = cid
                            present.add(cid)
                            break
            if not any(cleaned) and enabled_ids:
                cleaned = (enabled_ids + [0] * 16)[:16]
            self.config.slot_assignments = cleaned

        if not self.config.focus_slot_assignments:
            self.config.focus_slot_assignments = list(self.config.slot_assignments[:16])
        else:
            padded_f = (list(self.config.focus_slot_assignments) + [0] * 16)[:16]
            cleaned_focus = [cid if cid in enabled_set else 0 for cid in padded_f]
            seen: Set[int] = set()
            dedup_focus: List[int] = []
            for cid in cleaned_focus:
                if cid > 0 and cid in seen:
                    dedup_focus.append(0)
                else:
                    if cid > 0:
                        seen.add(cid)
                    dedup_focus.append(cid)
            for cid in enabled_ids:
                if cid not in seen:
                    for i in range(16):
                        if dedup_focus[i] == 0:
                            dedup_focus[i] = cid
                            seen.add(cid)
                            break
            if not any(dedup_focus) and enabled_ids:
                dedup_focus = (enabled_ids + [0] * 16)[:16]
            self.config.focus_slot_assignments = dedup_focus

        for custom in self.config.custom_layouts:
            custom.cameras = [cid if cid in enabled_set else 0 for cid in custom.cameras]

    def _sync_available_layouts_ui(self):
        """
        Dynamically populate the main toolbar Layout dropdown and each tile's context menu
        with only the layouts suitable for the number of configured/enabled cameras.
        """
        avail_layouts = self.config.get_available_layouts()
        valid_codes = {code for _lbl, code in avail_layouts}

        if self.current_layout_mode not in valid_codes:
            self.current_layout_mode = 4
        if self.previous_layout_mode not in valid_codes:
            self.previous_layout_mode = 4

        self.combo_layout.blockSignals(True)
        self.combo_layout.clear()
        for label, code in avail_layouts:
            self.combo_layout.addItem(label, code)
        idx = self.combo_layout.findData(self.current_layout_mode)
        if idx >= 0:
            self.combo_layout.setCurrentIndex(idx)
        self.combo_layout.blockSignals(False)

        for tile in self.tiles.values():
            tile.set_available_layouts(avail_layouts)

    def _get_channel_config(self, channel_id: int) -> Optional[CameraChannelConfig]:
        for ch in self.config.channels:
            if ch.channel_id == channel_id:
                return ch
        return None

    def _get_available_cameras_list(self) -> List[Tuple[int, str, bool]]:
        """Return only active/enabled cameras from Settings."""
        return [(ch.channel_id, ch.name, ch.enabled) for ch in self.config.channels if ch.enabled]

    def _apply_theme(self):
        self.setStyleSheet(
            """
            QMainWindow {
                background-color: #000000;
                color: #e4e8f0;
            }
            QWidget#gridContainer {
                background-color: #000000;
            }
            QFrame#topToolbar {
                background-color: #131722;
                border-bottom: 1px solid #242b3a;
            }
            QLabel#brandLabel {
                color: #ffffff;
                font-size: 16px;
                font-weight: 800;
                letter-spacing: 0.5px;
            }
            QLabel#deviceSubLabel {
                color: #8b95a7;
                font-size: 12px;
                padding-left: 6px;
            }
            QPushButton {
                background-color: #1e2433;
                color: #dce2ee;
                border: 1px solid #2f384d;
                border-radius: 5px;
                padding: 5px 9px;
                font-family: "Segoe UI", sans-serif;
                font-size: 12px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #293145;
                border-color: #3f4b66;
            }
            QPushButton:checked {
                background-color: #2c364c;
                border: 1px solid #a83838;
                color: #ffffff;
            }
            QPushButton#powerOnBtn {
                background-color: #26332d;
                border: 1px solid #2ecc71;
            }
            QPushButton#powerOnBtn:hover {
                background-color: #304239;
            }
            QPushButton#powerOffBtn {
                background-color: #e03e3e;
                border: 1px solid #e03e3e;
            }
            QPushButton#powerOffBtn:hover {
                background-color: #c93333;
            }
            QComboBox {
                background-color: #1e2433;
                color: #e4e8f0;
                border: 1px solid #2f384d;
                border-radius: 5px;
                padding: 5px 10px;
                font-size: 12px;
                font-weight: 600;
            }
            QComboBox QAbstractItemView {
                background-color: #141820;
                color: #e4e8f0;
                selection-background-color: #e03e3e;
                selection-color: #ffffff;
                border: 1px solid #2e3646;
            }
            QStatusBar {
                background-color: #11151f;
                color: #8d97ab;
                border-top: 1px solid #222836;
                font-size: 12px;
            }
            """
        )

    def _build_ui(self):
        central = QWidget(self)
        self.setCentralWidget(central)
        main_vbox = QVBoxLayout(central)
        main_vbox.setContentsMargins(0, 0, 0, 0)
        main_vbox.setSpacing(0)

        # Top Control Bar
        self.toolbar_frame = QFrame()
        self.toolbar_frame.setObjectName("topToolbar")
        self.toolbar_frame.setFixedHeight(50)
        tb_layout = QHBoxLayout(self.toolbar_frame)
        tb_layout.setContentsMargins(14, 6, 14, 6)
        tb_layout.setSpacing(8)

        # Brand & Device Info
        lbl_brand = QLabel("HIKVIEW")
        lbl_brand.setObjectName("brandLabel")
        tb_layout.addWidget(lbl_brand)

        self.lbl_device_info = QLabel()
        self.lbl_device_info.setObjectName("deviceSubLabel")
        self._update_header_label()
        tb_layout.addWidget(self.lbl_device_info)

        tb_layout.addStretch()

        # Combined View Layout Dropdown (Single, Quad, Focus)
        lbl_layout = QLabel("Layout:")
        lbl_layout.setStyleSheet("color: #9aa4b8; font-size: 12px; font-weight: 600;")
        tb_layout.addWidget(lbl_layout)

        self.combo_layout = QComboBox()
        self.combo_layout.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.combo_layout.setToolTip("Switch camera view layout (Single 1×1, Quad 2×2, or Focus 1+3)")
        self.combo_layout.addItem("Single (1×1)", 1)
        self.combo_layout.addItem("Quad (2×2)", 4)
        self.combo_layout.addItem("Focus (1+3)", 13)
        self.combo_layout.currentIndexChanged.connect(self._on_layout_combo_changed)
        tb_layout.addWidget(self.combo_layout)

        # Custom Layouts Icon Button
        self.btn_custom_layout = QPushButton()
        self.btn_custom_layout.setIcon(create_layout_icon())
        self.btn_custom_layout.setIconSize(QSize(18, 18))
        self.btn_custom_layout.setFixedSize(36, 34)
        self.btn_custom_layout.setToolTip("Custom Layouts (create, edit, delete)")
        self.btn_custom_layout.clicked.connect(self._show_custom_layout_menu)
        tb_layout.addWidget(self.btn_custom_layout)

        tb_layout.addSpacing(6)

        # Full Screen Icon Button
        self.btn_fullscreen = QPushButton()
        self.btn_fullscreen.setIcon(create_fullscreen_icon())
        self.btn_fullscreen.setIconSize(QSize(18, 18))
        self.btn_fullscreen.setFixedSize(36, 34)
        self.btn_fullscreen.setCheckable(True)
        self.btn_fullscreen.setToolTip("Full Screen (F11)")
        self.btn_fullscreen.clicked.connect(self.toggle_fullscreen)
        tb_layout.addWidget(self.btn_fullscreen)

        # Settings Gear Icon Button
        self.btn_settings = QPushButton()
        self.btn_settings.setIcon(create_settings_icon())
        self.btn_settings.setIconSize(QSize(18, 18))
        self.btn_settings.setFixedSize(36, 34)
        self.btn_settings.setToolTip("Settings")
        self.btn_settings.clicked.connect(self.open_settings_dialog)
        tb_layout.addWidget(self.btn_settings)

        # Connect / Disconnect Power Icon Button
        self.btn_connect = QPushButton()
        self.btn_connect.setFixedSize(36, 34)
        self.btn_connect.setIconSize(QSize(18, 18))
        self._update_power_button_appearance()
        self.btn_connect.clicked.connect(self._on_connect_button_clicked)
        tb_layout.addWidget(self.btn_connect)

        main_vbox.addWidget(self.toolbar_frame)

        # Video Grid Viewport Container (pure black background)
        self.grid_container = QWidget()
        self.grid_container.setObjectName("gridContainer")
        self.grid_layout = QGridLayout(self.grid_container)
        self.grid_layout.setContentsMargins(1, 1, 1, 1)
        self.grid_layout.setSpacing(1)
        main_vbox.addWidget(self.grid_container, stretch=1)

        # Create the 16 Viewport Tile Widgets (Slots 0..15) so layouts from 1x1 up to 4x4 are supported
        avail_cams = self._get_available_cameras_list()
        slot_list = self._active_slot_list()
        for slot_idx in range(16):
            assigned_cid = slot_list[slot_idx]
            ch_cfg = self._get_channel_config(assigned_cid)
            cname = ch_cfg.name if (ch_cfg and ch_cfg.enabled) else ""
            tile = CameraTileWidget(
                slot_index=slot_idx,
                channel_id=assigned_cid if (ch_cfg and ch_cfg.enabled) else 0,
                camera_name=cname,
                maintain_aspect_ratio=self.config.maintain_aspect_ratio,
                show_osd=self.config.show_osd_overlay,
                parent=self.grid_container,
            )
            tile.set_available_cameras(avail_cams)
            tile.selected.connect(self._on_tile_selected)
            tile.double_clicked.connect(self._on_tile_double_clicked)
            tile.camera_assigned.connect(self.assign_camera_to_slot)
            tile.slot_swapped.connect(self.swap_slots)
            tile.layout_mode_requested.connect(self.set_layout_mode)
            tile.promote_to_focus_requested.connect(self.promote_side_slot_to_large_focus)
            tile.stream_type_requested.connect(self._on_tile_stream_type_requested)
            tile.reconnect_requested.connect(self.reconnect_channel)
            tile.disconnect_requested.connect(self.stop_channel)
            tile.snapshot_requested.connect(self.take_snapshot)
            tile.fullscreen_requested.connect(self.toggle_fullscreen)
            tile.viewport_changed.connect(self._on_tile_viewport_changed)
            self.tiles[slot_idx] = tile

        # Status Bar
        self.status_bar = QStatusBar(self)
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage(
            "Ready — Hover any camera view to access Snapshot, Digital Zoom, and Camera selection • Double-click to solo/swap"
        )

    def _update_power_button_appearance(self):
        """Update the Power button icon, color, and tooltip based on streaming state."""
        if self.is_streaming:
            self.btn_connect.setIcon(create_power_icon("#2ecc71"))
            self.btn_connect.setObjectName("powerOnBtn")
            self.btn_connect.setToolTip("Disconnect All Streams")
        else:
            self.btn_connect.setIcon(create_power_icon("#ffffff"))
            self.btn_connect.setObjectName("powerOffBtn")
            self.btn_connect.setToolTip("Connect Live Streams")
        self.btn_connect.style().unpolish(self.btn_connect)
        self.btn_connect.style().polish(self.btn_connect)

    def _setup_shortcuts(self):
        QShortcut(QKeySequence(Qt.Key.Key_F11), self, activated=self.toggle_fullscreen)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, activated=self._exit_fullscreen_if_active)
        QShortcut(QKeySequence("F"), self, activated=self.toggle_fullscreen)

        QShortcut(QKeySequence("G"), self, activated=lambda: self.set_layout_mode(4))
        QShortcut(QKeySequence("1"), self, activated=lambda: self._solo_slot_shortcut(0))
        QShortcut(QKeySequence("2"), self, activated=lambda: self._solo_slot_shortcut(1))
        QShortcut(QKeySequence("3"), self, activated=lambda: self._solo_slot_shortcut(2))
        QShortcut(QKeySequence("4"), self, activated=lambda: self._solo_slot_shortcut(3))
        QShortcut(QKeySequence("S"), self, activated=self._take_selected_snapshot)

    def _solo_slot_shortcut(self, slot_idx: int):
        source_mode = self.previous_layout_mode if self.current_layout_mode == 1 else self.current_layout_mode
        custom = self.config.get_custom_layout(source_mode)
        if custom is not None and slot_idx >= len(custom.views):
            return
        if slot_idx in self.tiles:
            self._on_tile_selected(slot_idx)
            self.set_layout_mode(1, target_slot=slot_idx)

    def _update_header_label(self):
        self.setWindowTitle(f"HikView — {self.config.device_model} Live Viewer")
        host_part = f" ({self.config.nvr_host}:{self.config.nvr_rtsp_port})" if self.config.nvr_host else ""
        self.lbl_device_info.setText(f"|  {self.config.device_model}{host_part}")

    def _on_layout_combo_changed(self, _index: int):
        mode = self.combo_layout.currentData()
        if mode is not None and int(mode) != self.current_layout_mode:
            self.set_layout_mode(int(mode))

    def _show_custom_layout_menu(self):
        menu = QMenu(self)
        menu.addAction("New Layout...", self._create_custom_layout)
        custom = self.config.get_custom_layout(self.current_layout_mode)
        if custom is not None:
            label = custom.name.replace("&", "&&")
            menu.addAction(f'Edit "{label}"...', lambda: self._edit_custom_layout(custom))
            menu.addAction(f'Delete "{label}"...', lambda: self._delete_custom_layout(custom))
        menu.exec(self.btn_custom_layout.mapToGlobal(self.btn_custom_layout.rect().bottomLeft()))

    def _create_custom_layout(self):
        """Open the editor on a square grid just large enough for the enabled cameras."""
        cam_ids = [cid for cid, _name, _enabled in self._get_available_cameras_list()]
        size = max(2, min(MAX_GRID, math.ceil(math.sqrt(len(cam_ids)))))
        next_id = max((cl.layout_id for cl in self.config.custom_layouts), default=0) + 1
        self._edit_custom_layout(CustomLayout(
            layout_id=next_id,
            name=f"Custom {next_id}",
            rows=size,
            cols=size,
            views=[[r, c, 1, 1] for r in range(size) for c in range(size)],
            cameras=(cam_ids + [0] * 16)[:16],
        ))

    def _edit_custom_layout(self, layout: CustomLayout):
        cameras = [(cid, name) for cid, name, _enabled in self._get_available_cameras_list()]
        dlg = LayoutEditorDialog(layout, cameras, parent=self)
        if not dlg.exec():
            return
        edited = dlg.result_layout
        for i, existing in enumerate(self.config.custom_layouts):
            if existing.layout_id == edited.layout_id:
                self.config.custom_layouts[i] = edited
                break
        else:
            self.config.custom_layouts.append(edited)
        self.config.save()
        self._sync_available_layouts_ui()
        self.set_layout_mode(edited.code, target_slot=0)

    def _delete_custom_layout(self, layout: CustomLayout):
        answer = QMessageBox.question(self, "Delete Layout", f'Delete the custom layout "{layout.name}"?')
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.config.custom_layouts = [
            cl for cl in self.config.custom_layouts if cl.layout_id != layout.layout_id
        ]
        self.config.save()
        self._sync_available_layouts_ui()
        self.set_layout_mode(self.current_layout_mode, target_slot=0)

    def _refresh_tiles_from_active_slot_list(self):
        """Update all 16 tile widgets to reflect the active layout's slot assignments and current worker state."""
        slot_list = self._active_slot_list()
        is_focus = self._is_focus_layout(self.current_layout_mode)
        for s_idx, tile in self.tiles.items():
            tile.current_layout_mode = self.current_layout_mode
            tile.in_focus_layout = is_focus
            cid = slot_list[s_idx]
            ch_cfg = self._get_channel_config(cid)
            if cid > 0 and ch_cfg and ch_cfg.enabled:
                tile.set_assigned_camera(cid, ch_cfg.name)
                if cid in self.workers:
                    w = self.workers[cid]
                    tile.set_status("connected", f"LIVE ({w.stream_type.upper()})")
                    picture = w.get_display_image()
                    if picture is not None:
                        tile.set_frame(picture)
                elif not self.is_streaming:
                    tile.clear_frame()
                    tile.set_status("disconnected", "Ready")
            else:
                tile.set_assigned_camera(0, "")

    def swap_slots(self, src_slot: int, dst_slot: int):
        """
        Swap the camera assignments between two slots (e.g. via drag-and-drop).
        Operates on focus_slot_assignments if in Focus mode, or slot_assignments otherwise.
        """
        if src_slot == dst_slot or src_slot not in self.tiles or dst_slot not in self.tiles:
            return

        active_list = self._active_slot_list()
        src_cid = active_list[src_slot]
        dst_cid = active_list[dst_slot]

        active_list[src_slot], active_list[dst_slot] = active_list[dst_slot], active_list[src_slot]
        self.config.save()

        self._refresh_tiles_from_active_slot_list()
        self._on_tile_selected(dst_slot)

        if self.is_streaming:
            self._sync_workers_with_slots()
            self._adjust_streams_for_layout()

        src_name = f"CH{src_cid:02d}" if src_cid > 0 else "Empty"
        dst_name = f"CH{dst_cid:02d}" if dst_cid > 0 else "Empty"
        self.status_bar.showMessage(f"Swapped View {src_slot + 1} ({src_name}) with View {dst_slot + 1} ({dst_name})", 4000)

    def promote_side_slot_to_large_focus(self, side_slot_index: int):
        """
        In Focus mode (1+3 or 1+5), move the camera from `side_slot_index` into the large primary view (slot 0),
        and swap the camera that was in slot 0 (if any) into `side_slot_index`.
        Does not affect `slot_assignments` (Grid layout order).
        """
        max_focus_slots = self._visible_slot_count_for_mode()
        if side_slot_index <= 0 or side_slot_index >= max_focus_slots:
            return
        focus_list = self.config.focus_slot_assignments
        focus_list[0], focus_list[side_slot_index] = focus_list[side_slot_index], focus_list[0]
        self.config.save()

        self._refresh_tiles_from_active_slot_list()
        self._on_tile_selected(0)
        if self.is_streaming:
            self._sync_workers_with_slots()
            self._adjust_streams_for_layout()

    def assign_camera_to_slot(self, slot_index: int, channel_id: int):
        """
        Assign an active camera (or 0 = None) to `slot_index` (0..15).
        - In Focus mode (`current_layout_mode in (13, 6)`):
          Updates `focus_slot_assignments` ONLY (preserving the user's Grid order in `slot_assignments`).
          If `channel_id > 0` was already present in another slot in Focus mode, swaps their positions
          so the same camera is never displayed twice and any displaced camera moves to the vacated view.
        - In custom layouts: updates that layout's own camera list, with the same swap behavior.
        - In Grid mode (2x2, 3x3, 4x4) or 1x1 Single mode:
          Updates `slot_assignments`.
        """
        if slot_index not in self.tiles:
            return

        active_list = self._active_slot_list()
        previous_cid_in_target = active_list[slot_index]

        is_custom = any(active_list is cl.cameras for cl in self.config.custom_layouts)
        if is_custom or self._is_focus_layout(self.current_layout_mode):
            if channel_id > 0:
                other_slot = None
                for idx, existing_cid in enumerate(active_list):
                    if idx != slot_index and existing_cid == channel_id:
                        other_slot = idx
                        break
                if other_slot is not None:
                    active_list[other_slot] = previous_cid_in_target
            active_list[slot_index] = channel_id
        else:
            active_list[slot_index] = channel_id
            if channel_id > 0 and channel_id not in self.config.focus_slot_assignments:
                for f_idx, f_cid in enumerate(self.config.focus_slot_assignments):
                    if f_cid == 0:
                        self.config.focus_slot_assignments[f_idx] = channel_id
                        break

        self.config.save()
        self._refresh_tiles_from_active_slot_list()

        if self.is_streaming:
            self._sync_workers_with_slots()
            self._adjust_streams_for_layout()

        ch_cfg = self._get_channel_config(channel_id)
        if channel_id > 0 and ch_cfg:
            self.status_bar.showMessage(f"Loaded CH{channel_id:02d} ({ch_cfg.name}) into View {slot_index + 1}", 4000)
        else:
            self.status_bar.showMessage(f"Cleared View {slot_index + 1}", 4000)

    def _on_tile_selected(self, slot_index: int):
        self.selected_slot = slot_index
        slot_list = self._active_slot_list()
        assigned_cid = slot_list[slot_index]
        if assigned_cid > 0:
            self.config.active_single_channel = assigned_cid

        for s_idx, tile in self.tiles.items():
            tile.set_selected(s_idx == slot_index)

    def _on_tile_double_clicked(self, slot_index: int):
        """
        - In Focus mode (1+3 or 1+5): Double-clicking one of the smaller side/bottom views (slots > 0)
          moves/swaps that camera into the large primary view (slot 0)!
          Double-clicking the large primary view (slot 0) solos it to 1x1 Full View.
        - In Grid mode (2x2, 3x3, 4x4): Double-clicking any view solos it to 1x1 Full View.
        - In 1x1 Single mode: Double-clicking restores the previous multi-camera layout.
        """
        if self._is_focus_layout(self.current_layout_mode) and slot_index > 0:
            if self.config.focus_slot_assignments[slot_index] > 0:
                self.promote_side_slot_to_large_focus(slot_index)
                return

        self._on_tile_selected(slot_index)
        if self.current_layout_mode != 1:
            self.previous_layout_mode = self.current_layout_mode
            self.set_layout_mode(1, target_slot=slot_index)
        else:
            restore_mode = self.previous_layout_mode if self.previous_layout_mode != 1 else 4
            self.set_layout_mode(restore_mode, target_slot=slot_index)

    def set_layout_mode(self, mode: int, target_slot: Optional[int] = None):
        avail_codes = {code for _lbl, code in self.config.get_available_layouts()}
        if mode not in avail_codes:
            mode = 4

        if self._is_focus_layout(mode) and not self._is_focus_layout(self.current_layout_mode):
            self._normalize_slot_assignments()
            if target_slot is None:
                target_slot = 0

        visible_count = self._visible_slot_count_for_mode(mode)
        if target_slot is not None:
            self.selected_slot = target_slot
        elif mode != 1 and self.selected_slot >= visible_count:
            self.selected_slot = 0

        # Remember where Single view was entered from (also via the dropdown or number keys)
        if mode == 1 and self.current_layout_mode != 1:
            self.previous_layout_mode = self.current_layout_mode
        self.current_layout_mode = mode

        # Sync the combined Layout dropdown
        idx = self.combo_layout.findData(mode)
        if idx >= 0 and self.combo_layout.currentIndex() != idx:
            self.combo_layout.blockSignals(True)
            self.combo_layout.setCurrentIndex(idx)
            self.combo_layout.blockSignals(False)

        self._refresh_tiles_from_active_slot_list()
        self._apply_grid_layout(mode, self.selected_slot)
        if self.is_streaming:
            self._sync_workers_with_slots()
            self._adjust_streams_for_layout()

    def _apply_grid_layout(self, mode: int, focus_slot: int):
        for i in reversed(range(self.grid_layout.count())):
            item = self.grid_layout.itemAt(i)
            if item and item.widget():
                self.grid_layout.removeWidget(item.widget())

        for tile in self.tiles.values():
            tile.hide()

        for r in range(MAX_GRID):
            self.grid_layout.setRowStretch(r, 0)
            self.grid_layout.setColumnStretch(r, 0)

        # Custom layouts may use small views, so relax the minimum tile size there
        custom = self.config.get_custom_layout(mode)
        for tile in self.tiles.values():
            tile.setMinimumSize(*((40, 24) if custom is not None else (220, 140)))

        if custom is not None:
            for s_idx, (r, c, row_span, col_span) in enumerate(custom.views):
                tile = self.tiles[s_idx]
                tile.show()
                self.grid_layout.addWidget(tile, r, c, row_span, col_span)
            for r in range(custom.rows):
                self.grid_layout.setRowStretch(r, 1)
            for c in range(custom.cols):
                self.grid_layout.setColumnStretch(c, 1)

        elif mode == 1:
            tile = self.tiles.get(focus_slot, self.tiles[0])
            tile.show()
            self.grid_layout.addWidget(tile, 0, 0, 1, 1)
            self.grid_layout.setRowStretch(0, 1)
            self.grid_layout.setColumnStretch(0, 1)

        elif mode == 13:
            # 1+3 Focus: Slot 0 spans rows 0..2, col 0; Slots 1..3 in col 1
            primary_tile = self.tiles[0]
            primary_tile.show()
            self.grid_layout.addWidget(primary_tile, 0, 0, 3, 1)

            for idx, s_idx in enumerate([1, 2, 3]):
                t = self.tiles[s_idx]
                t.show()
                self.grid_layout.addWidget(t, idx, 1, 1, 1)

            self.grid_layout.setColumnStretch(0, 3)
            self.grid_layout.setColumnStretch(1, 1)
            for r in range(3):
                self.grid_layout.setRowStretch(r, 1)

        elif mode == 6:
            # 1+5 Focus: 3x3 grid where Slot 0 spans rows 0..1, cols 0..1;
            # Slots 1, 2 on right column (rows 0, 1, col 2); Slots 3, 4, 5 along bottom row (row 2, cols 0..2)
            primary_tile = self.tiles[0]
            primary_tile.show()
            self.grid_layout.addWidget(primary_tile, 0, 0, 2, 2)

            side_positions = [
                (1, 0, 2),
                (2, 1, 2),
                (3, 2, 0),
                (4, 2, 1),
                (5, 2, 2),
            ]
            for s_idx, r, c in side_positions:
                t = self.tiles[s_idx]
                t.show()
                self.grid_layout.addWidget(t, r, c, 1, 1)

            for i in range(3):
                self.grid_layout.setRowStretch(i, 1)
                self.grid_layout.setColumnStretch(i, 1)

        elif mode == 9:
            # 3x3 Grid (Slots 0..8)
            for s_idx in range(9):
                tile = self.tiles[s_idx]
                tile.show()
                r, c = divmod(s_idx, 3)
                self.grid_layout.addWidget(tile, r, c, 1, 1)
            for i in range(3):
                self.grid_layout.setRowStretch(i, 1)
                self.grid_layout.setColumnStretch(i, 1)

        elif mode == 16:
            # 4x4 Grid (Slots 0..15)
            for s_idx in range(16):
                tile = self.tiles[s_idx]
                tile.show()
                r, c = divmod(s_idx, 4)
                self.grid_layout.addWidget(tile, r, c, 1, 1)
            for i in range(4):
                self.grid_layout.setRowStretch(i, 1)
                self.grid_layout.setColumnStretch(i, 1)

        else:
            # 2x2 Quad Grid (Slots 0..3)
            positions = [(0, 0), (0, 1), (1, 0), (1, 1)]
            for idx, s_idx in enumerate([0, 1, 2, 3]):
                tile = self.tiles[s_idx]
                tile.show()
                r, c = positions[idx]
                self.grid_layout.addWidget(tile, r, c, 1, 1)

            self.grid_layout.setRowStretch(0, 1)
            self.grid_layout.setRowStretch(1, 1)
            self.grid_layout.setColumnStretch(0, 1)
            self.grid_layout.setColumnStretch(1, 1)

        self._on_tile_selected(focus_slot)

    def _determine_stream_type(self, ch_cfg: CameraChannelConfig) -> str:
        """Determine whether a channel should use 'main' (HD) or 'sub' (Fluent SD)."""
        if ch_cfg.channel_id in self.manual_stream_override:
            return self.manual_stream_override[ch_cfg.channel_id]

        if ch_cfg.preferred_stream in ("main", "sub"):
            return ch_cfg.preferred_stream

        if not self.config.auto_substream_in_multi:
            return "main"

        slot_list = self._active_slot_list()
        if self.current_layout_mode == 1:
            focus_cid = slot_list[self.selected_slot]
            return "main" if ch_cfg.channel_id == focus_cid else "sub"
        elif self._is_focus_layout(self.current_layout_mode):
            large_cid = self.config.focus_slot_assignments[0]
            return "main" if ch_cfg.channel_id == large_cid else "sub"
        custom = self.config.get_custom_layout(self.current_layout_mode)
        if custom is not None:
            large_cids = {custom.cameras[i] for i in custom.large_view_indexes()}
            return "main" if ch_cfg.channel_id in large_cids else "sub"
        else:
            return "sub"

    def _adjust_streams_for_layout(self):
        """
        Match each stream's quality to the layout: main stream for large or maximized views, sub-stream for
        the rest. The old stream keeps playing until the new one has a picture, so switching never shows a
        black or frozen view.
        """
        if not self.is_streaming:
            return

        for ch_cfg in self.config.channels:
            cid = ch_cfg.channel_id
            if cid not in self.workers:
                continue

            worker = self.workers[cid]
            desired_stream = self._determine_stream_type(ch_cfg)
            # Same quality as now: keep the running connection. Otherwise the current stream stays live
            # until the new one delivers its first picture
            if worker.isRunning() and worker.has_frame() and worker.stream_type == desired_stream:
                self._drop_upcoming(cid)
                continue

            url = ch_cfg.build_rtsp_url(
                nvr_host=self.config.nvr_host,
                nvr_rtsp_port=self.config.nvr_rtsp_port,
                nvr_username=self.config.nvr_username,
                nvr_password=self.config.nvr_password,
                stream_type=desired_stream,
                url_style=self.config.url_style,
            )
            if worker.isRunning() and worker.has_frame():
                self._start_upcoming(ch_cfg, desired_stream, url)
            elif worker.stream_type != desired_stream or worker.rtsp_url != url:
                worker.update_stream_config(
                    rtsp_url=url,
                    stream_type=desired_stream,
                    transport=self.config.rtsp_transport,
                )

    def _retire(self, worker: RTSPStreamWorker):
        """Stop a worker without waiting for it."""
        for signal in (worker.frame_ready, worker.status_changed, worker.stats_updated):
            try:
                signal.disconnect()
            except TypeError:
                pass
        worker.request_stop()
        self._retiring = [w for w in self._retiring if not w.isFinished()] + [worker]

    def _drop_upcoming(self, channel_id: int):
        worker = self._upcoming.pop(channel_id, None)
        if worker is not None:
            self._retire(worker)

    def _start_upcoming(self, ch_cfg: CameraChannelConfig, stream_type: str, url: str):
        """Open a second connection with another quality; it takes over when its first picture arrives."""
        cid = ch_cfg.channel_id
        pending = self._upcoming.get(cid)
        if pending is not None and pending.stream_type == stream_type and pending.rtsp_url == url:
            return
        self._drop_upcoming(cid)
        worker = RTSPStreamWorker(
            channel_id=cid,
            rtsp_url=url,
            stream_type=stream_type,
            transport=self.config.rtsp_transport,
            reconnect_interval=self.config.reconnect_interval_sec,
            camera_name=ch_cfg.name,
        )
        worker.frame_ready.connect(self._on_upcoming_frame)
        self._upcoming[cid] = worker
        self._sync_worker_target_sizes()
        worker.start()

    def _on_upcoming_frame(self, channel_id: int, qimg: QImage):
        worker = self._upcoming.get(channel_id)
        if worker is None or not worker.has_frame():
            return
        del self._upcoming[channel_id]
        old = self.workers.get(channel_id)
        if old is not None:
            self._retire(old)
        worker.frame_ready.disconnect(self._on_upcoming_frame)
        self.workers[channel_id] = worker
        self._connect_worker(worker)
        self._on_worker_status(channel_id, "connected", f"LIVE ({worker.stream_type.upper()})")
        self._on_worker_frame(channel_id, qimg)

    def _connect_worker(self, worker: RTSPStreamWorker):
        worker.frame_ready.connect(self._on_worker_frame)
        worker.status_changed.connect(self._on_worker_status)
        worker.stats_updated.connect(self._on_worker_stats)

    def _on_tile_stream_type_requested(self, channel_id: int, stream_type: str):
        self.manual_stream_override[channel_id] = stream_type
        if self.is_streaming:
            self._adjust_streams_for_layout()
        else:
            self.status_bar.showMessage(f"Channel {channel_id} set to {stream_type.upper()} stream.")

    def _on_connect_button_clicked(self):
        if self.is_streaming:
            self.stop_all_streams()
        else:
            self.start_all_streams()

    def _get_active_channel_ids(self) -> Set[int]:
        """
        Return all camera channel IDs that should be streaming while surveillance is active.
        Keeps all enabled layout channels streaming continuously in the background so that
        switching between Full Screen, Single (1x1), and Multiview layouts is instantaneous
        without dropping RTSP connections or reloading feeds (identical to iVMS-4200).
        """
        configured_cids = set(self.config.slot_assignments) | set(self.config.focus_slot_assignments)
        for custom in self.config.custom_layouts:
            configured_cids |= set(custom.cameras)
        enabled_cids = {ch.channel_id for ch in self.config.channels if ch.enabled}
        assigned_enabled = {cid for cid in configured_cids if cid in enabled_cids and cid > 0}
        return assigned_enabled if assigned_enabled else enabled_cids

    def _on_tile_viewport_changed(self, slot_index: int):
        """Sync target viewport dimensions with background workers when a tile resizes or zooms."""
        self._sync_worker_target_sizes()
        tile = self.tiles.get(slot_index)
        if tile is not None and tile.channel_id > 0 and tile.get_zoom_norm_rect() is not None:
            w = self.workers.get(tile.channel_id)
            if w is not None:
                bgr = w.get_latest_frame()
                if bgr is not None and len(bgr.shape) == 3 and bgr.shape[2] == 3:
                    h, width, _ch = bgr.shape
                    qimg = QImage(bgr.data, width, h, int(bgr.strides[0]), QImage.Format.Format_BGR888)
                    qimg._frame_ref = bgr
                    tile.set_frame(qimg)

    def _sync_worker_target_sizes(self):
        """
        Update each active RTSPStreamWorker with the maximum display viewport size of the
        tile(s) showing its channel so frame scaling runs off-thread in C++.
        """
        if not self.workers:
            return
        vis_count = self._visible_slot_count_for_mode(self.current_layout_mode)
        visible_slots = [self.selected_slot] if self.current_layout_mode == 1 else list(range(vis_count))

        for cid, worker in list(self.workers.items()) + list(self._upcoming.items()):
            max_w = 0
            max_h = 0
            any_zoomed = False
            for s_idx in visible_slots:
                t = self.tiles.get(s_idx)
                if t is not None and t.channel_id == cid:
                    ratio = t.devicePixelRatioF()  # Windows display scaling: draw at real screen resolution
                    max_w = max(max_w, round(t.width() * ratio))
                    max_h = max(max_h, round(t.height() * ratio))
                    if t.get_zoom_norm_rect() is not None:
                        any_zoomed = True
            worker.set_target_render_params(
                width=max_w,
                height=max_h,
                maintain_aspect=self.config.maintain_aspect_ratio,
                is_zoomed=any_zoomed,
                max_fps=0 if self.current_layout_mode == 1 else self.GRID_FPS,
            )

    def _sync_workers_with_slots(self):
        """
        Ensure background stream workers are running for all active cameras.
        Does not stop background cameras during layout transitions, ensuring continuous live streaming.
        """
        active_cids = self._get_active_channel_ids()

        # Stop only channels that are no longer configured or have been disabled
        for running_cid in list(self.workers.keys()):
            if running_cid not in active_cids:
                self.stop_channel(running_cid)

        # Start workers for any configured active channels not yet streaming
        for cid in active_cids:
            ch_cfg = self._get_channel_config(cid)
            if ch_cfg and ch_cfg.enabled and cid not in self.workers:
                self._start_channel_worker(ch_cfg)

        self._sync_worker_target_sizes()

    def start_all_streams(self):
        self.stop_all_streams()
        self.is_streaming = True
        self._update_power_button_appearance()
        self._sync_workers_with_slots()

    def _start_channel_worker(self, ch_cfg: CameraChannelConfig):
        cid = ch_cfg.channel_id
        stream_type = self._determine_stream_type(ch_cfg)
        rtsp_url = ch_cfg.build_rtsp_url(
            nvr_host=self.config.nvr_host,
            nvr_rtsp_port=self.config.nvr_rtsp_port,
            nvr_username=self.config.nvr_username,
            nvr_password=self.config.nvr_password,
            stream_type=stream_type,
            url_style=self.config.url_style,
        )

        worker = RTSPStreamWorker(
            channel_id=cid,
            rtsp_url=rtsp_url,
            stream_type=stream_type,
            transport=self.config.rtsp_transport,
            reconnect_interval=self.config.reconnect_interval_sec,
            camera_name=ch_cfg.name,
            parent=None,
        )
        self._connect_worker(worker)
        self.workers[cid] = worker
        self._sync_worker_target_sizes()
        worker.start()

    def reconnect_channel(self, channel_id: int):
        self.stop_channel(channel_id)
        ch_cfg = self._get_channel_config(channel_id)
        if ch_cfg and ch_cfg.enabled:
            self.is_streaming = True
            self._update_power_button_appearance()
            self._start_channel_worker(ch_cfg)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            is_min = self.isMinimized()
            for worker in self.workers.values():
                worker.set_paused(is_min)

    def stop_channel(self, channel_id: int):
        self._drop_upcoming(channel_id)
        worker = self.workers.pop(channel_id, None)
        if worker is not None:
            try:
                worker.frame_ready.disconnect()
                worker.status_changed.disconnect()
                worker.stats_updated.disconnect()
            except Exception:
                pass
            worker.stop()
            if worker.isFinished():
                worker.deleteLater()
            else:
                worker.finished.connect(worker.deleteLater)
        for tile in self.tiles.values():
            if tile.channel_id == channel_id:
                tile.clear_frame()
                tile.set_status("disconnected", "Stopped")
        if not self.workers:
            self.is_streaming = False
            self._update_power_button_appearance()

    def stop_all_streams(self):
        for cid in list(self.workers.keys()):
            self.stop_channel(cid)
        self.is_streaming = False
        self._update_header_label()
        self._update_power_button_appearance()

    def _on_worker_frame(self, channel_id: int, qimg: QImage):
        worker = self.workers.get(channel_id)
        if worker is not None:
            latest = worker.consume_latest_frame()
            if latest is not None:
                qimg = latest
        for tile in self.tiles.values():
            if tile.channel_id == channel_id and tile.isVisible():
                tile.set_frame(qimg)

    def _on_worker_status(self, channel_id: int, state: str, message: str):
        for tile in self.tiles.values():
            if tile.channel_id == channel_id:
                tile.set_status(state, message)

    def _on_worker_stats(self, channel_id: int, fps: float, width: int, height: int, stream_type: str):
        for tile in self.tiles.values():
            if tile.channel_id == channel_id:
                tile.set_stats(fps, width, height, stream_type)

    def _take_selected_snapshot(self):
        slot_list = self._active_slot_list()
        cid = slot_list[self.selected_slot]
        if cid <= 0:
            QMessageBox.information(self, "Snapshot", f"View {self.selected_slot + 1} has no active camera assigned.")
            return
        self.take_snapshot(self.selected_slot, cid)

    def take_snapshot(self, slot_index: int, channel_id: int):
        """
        Save a clean PNG snapshot of `slot_index` / `channel_id` directly from the decoded video frame
        (never includes the camera title bar or UI chrome). If the tile is currently digitally zoomed,
        crops the snapshot to match the zoomed view area.
        """
        worker = self.workers.get(channel_id)
        if worker is None:
            QMessageBox.information(self, "Snapshot", f"Camera CH{channel_id:02d} is not currently streaming.")
            return

        bgr = worker.get_latest_frame()
        if bgr is None:
            QMessageBox.information(self, "Snapshot", f"No video frame available yet on Camera CH{channel_id:02d}.")
            return

        tile = self.tiles.get(slot_index)
        if tile is not None:
            zoom_rect = tile.get_zoom_norm_rect()
            if zoom_rect is not None:
                ih, iw = bgr.shape[:2]
                sx = max(0, int(zoom_rect.x() * iw))
                sy = max(0, int(zoom_rect.y() * ih))
                sw = max(1, int(zoom_rect.width() * iw))
                sh = max(1, int(zoom_rect.height() * ih))
                bgr = bgr[sy : min(ih, sy + sh), sx : min(iw, sx + sw)]
            tile.trigger_snapshot_feedback()

        snap_dir = Path(self.config.snapshot_dir)
        snap_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = snap_dir / f"HikView_CH{channel_id:02d}_{ts}.png"
        cv2.imwrite(str(filename), bgr)
        self.status_bar.showMessage(f"Snapshot saved to: {filename}", 6000)

    def _apply_always_on_top(self):
        """Apply or remove the Windows Always-on-Top window flag without losing window state."""
        on_top = bool(self.config.always_on_top)
        was_visible = self.isVisible()
        was_fullscreen = self.isFullScreen()
        was_maximized = self.isMaximized()

        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, on_top)

        if was_visible:
            if was_fullscreen:
                self.showFullScreen()
            elif was_maximized:
                self.showMaximized()
            else:
                self.show()

        if sys.platform == "win32":
            try:
                hwnd = int(self.winId())
                hwnd_flag = -1 if on_top else -2  # HWND_TOPMOST = -1, HWND_NOTOPMOST = -2
                swp_flags = 0x0001 | 0x0002 | 0x0010  # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
                ctypes.windll.user32.SetWindowPos(hwnd, hwnd_flag, 0, 0, 0, 0, swp_flags)
            except Exception:
                pass

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self._exit_fullscreen_if_active()
        else:
            self.toolbar_frame.hide()
            self.status_bar.hide()
            self.showFullScreen()
            self.btn_fullscreen.setChecked(True)
            if self.config.always_on_top:
                self._apply_always_on_top()

    def _exit_fullscreen_if_active(self):
        if self.isFullScreen():
            self.showNormal()
            self.toolbar_frame.show()
            self.status_bar.show()
            self.btn_fullscreen.setChecked(False)
            if self.config.always_on_top:
                self._apply_always_on_top()

    def open_settings_dialog(self):
        dlg = SettingsDialog(self.config, parent=self)
        if dlg.exec():
            was_streaming = self.is_streaming
            self.stop_all_streams()
            self.config = dlg.config
            self._normalize_slot_assignments()
            self.manual_stream_override.clear()
            self._update_header_label()
            self._apply_always_on_top()

            avail_cams = self._get_available_cameras_list()
            for tile in self.tiles.values():
                tile.set_available_cameras(avail_cams)
                tile.maintain_aspect_ratio = self.config.maintain_aspect_ratio
                tile.show_osd = self.config.show_osd_overlay

            self._sync_available_layouts_ui()
            self.set_layout_mode(self.current_layout_mode, self.selected_slot)

            if was_streaming:
                self.start_all_streams()
            else:
                self.status_bar.showMessage("Settings saved. Click the Power button to start streaming.", 5000)

    def closeEvent(self, event):
        valid_codes = {code for _lbl, code in self.config.get_available_layouts()}
        self.config.default_layout = self.current_layout_mode if self.current_layout_mode in valid_codes else 4
        try:
            self.config.save()
        except Exception as save_err:
            logging.error("Failed to save configuration during window close: %s", save_err)

        # Stop and cleanly wait for all background stream worker threads concurrently
        self.hide()
        for cid in list(self._upcoming):
            self._drop_upcoming(cid)
        active_workers = list(self.workers.values())
        self.workers.clear()
        for w in active_workers:
            try:
                w.frame_ready.disconnect()
                w.status_changed.disconnect()
                w.stats_updated.disconnect()
            except Exception:
                pass
            w.request_stop()

        # A thread blocked in a slow connection cannot be interrupted, and destroying a running QThread
        # aborts the process. Keep those referenced; main() exits without running destructors.
        self._unfinished_workers = []
        deadline = time.monotonic() + 1.5
        for w in active_workers:
            if w.wait(max(0, int((deadline - time.monotonic()) * 1000))):
                w.deleteLater()
            else:
                self._unfinished_workers.append(w)

        self.is_streaming = False
        super().closeEvent(event)
