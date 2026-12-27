"""
User-defined camera layouts: data model and the visual layout editor.

A layout is a rows x cols base grid on which up to 16 rectangular views are placed.
Each view can span any number of cells, so views of different sizes can be mixed freely.
"""

from copy import deepcopy
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from PyQt6.QtCore import QPoint, QRect, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPen
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

MAX_VIEWS = 16
MAX_GRID = 36  # fine enough to mix rows of 2, 3, 4, 5 or 6 views
# Custom layout codes start here so they never collide with the built-in codes (1, 4, 6, 9, 13, 16)
CUSTOM_CODE_BASE = 1000


@dataclass
class CustomLayout:
    """views[i] = [row, col, row_span, col_span]; cameras[i] = channel_id shown there (0 = empty)."""
    layout_id: int = 1
    name: str = "Custom"
    rows: int = 4
    cols: int = 4
    views: List[List[int]] = field(default_factory=list)
    cameras: List[int] = field(default_factory=list)

    @property
    def code(self) -> int:
        return CUSTOM_CODE_BASE + self.layout_id

    def large_view_indexes(self) -> List[int]:
        """Views worth an HD stream: a quarter of the grid or more, or the (up to 4) largest ones."""
        areas = [v[2] * v[3] for v in self.views]
        if not areas or min(areas) == max(areas):
            return [0] if len(areas) == 1 else []
        largest = max(areas)
        use_largest = areas.count(largest) <= 4
        return [
            i for i, a in enumerate(areas)
            if a * 4 >= self.rows * self.cols or (use_largest and a == largest)
        ]

    @classmethod
    def from_dict(cls, data) -> Optional["CustomLayout"]:
        """Build a layout from saved JSON. Returns None if it is not a usable layout."""
        try:
            rows, cols = int(data["rows"]), int(data["cols"])
            layout_id = int(data["layout_id"])
            views = [[int(n) for n in v] for v in data["views"]]
            cameras = [int(c) for c in data.get("cameras", [])]
            name = str(data.get("name") or "Custom")
        except (KeyError, TypeError, ValueError, AttributeError):
            return None
        if layout_id < 1 or not (1 <= rows <= MAX_GRID and 1 <= cols <= MAX_GRID):
            return None
        if not 1 <= len(views) <= MAX_VIEWS:
            return None
        used = set()
        for v in views:
            if len(v) != 4:
                return None
            r, c, rs, cs = v
            if r < 0 or c < 0 or rs < 1 or cs < 1 or r + rs > rows or c + cs > cols:
                return None
            cells = {(y, x) for y in range(r, r + rs) for x in range(c, c + cs)}
            if cells & used:
                return None
            used |= cells
        # Slots without a view must stay empty, otherwise a camera could end up hidden there
        cameras = [max(0, c) for c in cameras[:len(views)]]
        cameras += [0] * (MAX_VIEWS - len(cameras))
        return cls(layout_id, name, rows, cols, views, cameras)


class LayoutCanvas(QWidget):
    """Grid canvas: drag across cells to create or merge views, click to select, right-click to remove."""

    selection_changed = pyqtSignal()
    views_changed = pyqtSignal()
    limit_reached = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = 4
        self.cols = 4
        self.items: List[Tuple[QRect, int]] = []  # (cell rect: x=col, y=row, camera id)
        self.selected = -1
        self.camera_names = {}
        self._drag_from: Optional[QPoint] = None
        self._drag_to: Optional[QPoint] = None
        self.setMinimumSize(640, 360)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    # --- Editing operations ---

    def _next_unused_camera(self) -> int:
        used = {cam for _r, cam in self.items}
        return next((cid for cid in self.camera_names if cid not in used), 0)

    def _index_at(self, cell: QPoint) -> int:
        return next((i for i, (r, _c) in enumerate(self.items) if r.contains(cell)), -1)

    def _absorb(self, rect: QRect) -> QRect:
        """Grow rect until it fully contains every view it touches."""
        grown = True
        while grown:
            grown = False
            for r, _cam in self.items:
                if r.intersects(rect) and not rect.contains(r):
                    rect = rect.united(r)
                    grown = True
        return rect

    def place_view(self, rect: QRect):
        """Create a view at rect, merging any views it touches."""
        rect = self._absorb(rect)
        absorbed = [it for it in self.items if rect.contains(it[0])]
        if not absorbed and len(self.items) >= MAX_VIEWS:
            self.limit_reached.emit()
            return
        self.items = [it for it in self.items if not rect.contains(it[0])]
        cam = next((c for _r, c in absorbed if c > 0), 0)
        if not absorbed:
            cam = self._next_unused_camera()
        self.items.append((rect, cam))
        self._changed(len(self.items) - 1)

    def remove_view(self, index: int):
        if 0 <= index < len(self.items):
            del self.items[index]
            self._changed(-1)

    def fill_empty(self):
        """Add 1x1 views in the uncovered cells, up to the view limit."""
        for y in range(self.rows):
            for x in range(self.cols):
                if self._index_at(QPoint(x, y)) < 0:
                    if len(self.items) >= MAX_VIEWS:
                        self._changed(self.selected)
                        self.limit_reached.emit()
                        return
                    self.items.append((QRect(x, y, 1, 1), self._next_unused_camera()))
        self._changed(self.selected)

    def clear(self):
        self.items = []
        self._changed(-1)

    def set_grid(self, rows: int, cols: int):
        """Resize the base grid, cropping views that no longer fit."""
        self.rows, self.cols = rows, cols
        bounds = QRect(0, 0, cols, rows)
        self.items = [(r.intersected(bounds), c) for r, c in self.items if r.intersects(bounds)]
        self._changed(-1)

    def set_selected_camera(self, channel_id: int):
        """Assign a camera to the selected view, swapping if another view already shows it."""
        if not 0 <= self.selected < len(self.items):
            return
        rect, previous = self.items[self.selected]
        if channel_id > 0:
            for i, (r, cam) in enumerate(self.items):
                if i != self.selected and cam == channel_id:
                    self.items[i] = (r, previous)
        self.items[self.selected] = (rect, channel_id)
        self._changed(self.selected)

    def _changed(self, selected: int):
        self.selected = selected
        self.update()
        self.views_changed.emit()
        self.selection_changed.emit()

    # --- Mouse / keyboard ---

    def _cell_at(self, pos: QPoint) -> QPoint:
        col = pos.x() * self.cols // max(1, self.width())
        row = pos.y() * self.rows // max(1, self.height())
        return QPoint(max(0, min(self.cols - 1, col)), max(0, min(self.rows - 1, row)))

    def _drag_rect(self) -> QRect:
        a, b = self._drag_from, self._drag_to
        return QRect(
            min(a.x(), b.x()), min(a.y(), b.y()), abs(a.x() - b.x()) + 1, abs(a.y() - b.y()) + 1
        )

    def mousePressEvent(self, event: QMouseEvent):
        cell = self._cell_at(event.pos())
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_from = self._drag_to = cell
            self.update()
        elif event.button() == Qt.MouseButton.RightButton and self._drag_from is None:
            self.remove_view(self._index_at(cell))

    def mouseMoveEvent(self, event: QMouseEvent):
        if self._drag_from is not None:
            self._drag_to = self._cell_at(event.pos())
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent):
        if event.button() != Qt.MouseButton.LeftButton or self._drag_from is None:
            return
        self._drag_to = self._cell_at(event.pos())
        rect = self._drag_rect()
        self._drag_from = self._drag_to = None
        index = self._index_at(rect.topLeft())
        if index >= 0 and self.items[index][0].contains(rect):
            self.selected = index
            self.update()
            self.selection_changed.emit()
        else:
            self.place_view(rect)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.remove_view(self.selected)
        else:
            super().keyPressEvent(event)

    # --- Painting ---

    def _pixel_rect(self, cells: QRect) -> QRect:
        x1 = cells.x() * self.width() // self.cols
        y1 = cells.y() * self.height() // self.rows
        x2 = (cells.x() + cells.width()) * self.width() // self.cols
        y2 = (cells.y() + cells.height()) * self.height() // self.rows
        return QRect(x1, y1, x2 - x1, y2 - y1)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#000000"))

        painter.setPen(QPen(QColor("#2b3344"), 1, Qt.PenStyle.DotLine))
        for y in range(self.rows):
            for x in range(self.cols):
                painter.drawRect(self._pixel_rect(QRect(x, y, 1, 1)).adjusted(0, 0, -1, -1))

        painter.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
        for i, (cells, cam) in enumerate(self.items):
            box = self._pixel_rect(cells).adjusted(2, 2, -3, -3)
            is_selected = i == self.selected
            painter.setPen(QPen(QColor("#e03e3e" if is_selected else "#4a5670"), 2))
            painter.setBrush(QColor("#2c364c" if is_selected else "#1e2433"))
            painter.drawRect(box)
            painter.setPen(QColor("#e4e8f0" if cam > 0 else "#6d788e"))
            text = f"CH{cam:02d}\n{self.camera_names.get(cam, '')}" if cam > 0 else "Empty"
            painter.drawText(
                box.adjusted(4, 2, -4, -2),
                int(Qt.AlignmentFlag.AlignCenter) | int(Qt.TextFlag.TextWordWrap),
                text,
            )

        if self._drag_from is not None and self._drag_from != self._drag_to:
            painter.setPen(QPen(QColor("#2ecc71"), 2))
            painter.setBrush(QColor(46, 204, 113, 60))
            painter.drawRect(self._pixel_rect(self._absorb(self._drag_rect())).adjusted(1, 1, -2, -2))
        painter.end()


class LayoutEditorDialog(QDialog):
    """Create or edit a CustomLayout. Read `result_layout` after the dialog is accepted."""

    def __init__(self, layout: CustomLayout, cameras: List[Tuple[int, str]], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Custom Layout Editor")
        self.result_layout = deepcopy(layout)
        self.setStyleSheet(
            """
            QDialog { background-color: #141820; }
            QLabel { color: #d5dce8; font-size: 12px; }
            QLineEdit, QSpinBox, QComboBox {
                background-color: #10141c; color: #edf0f7;
                border: 1px solid #2f384a; border-radius: 4px; padding: 5px 8px;
            }
            QPushButton:disabled { color: #5d6678; }
            QPushButton#primaryBtn { background-color: #e03e3e; border-color: #e03e3e; color: #ffffff; }
            QPushButton#primaryBtn:disabled { background-color: #4a2a2e; border-color: #4a2a2e; }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        self.edit_name = QLineEdit(layout.name)
        self.edit_name.setMaxLength(40)
        self.spin_cols = QSpinBox()
        self.spin_rows = QSpinBox()
        for spin, value in ((self.spin_cols, layout.cols), (self.spin_rows, layout.rows)):
            spin.setRange(1, MAX_GRID)
            spin.setValue(value)
            # Typing "18" must not pass through 1, which would crop the existing views
            spin.setKeyboardTracking(False)
        top.addWidget(QLabel("Name:"))
        top.addWidget(self.edit_name, stretch=1)
        top.addWidget(QLabel("Columns:"))
        top.addWidget(self.spin_cols)
        top.addWidget(QLabel("Rows:"))
        top.addWidget(self.spin_rows)
        root.addLayout(top)

        hint = QLabel(
            "Drag across cells to create a view or merge views  •  Click to select  •  "
            "Right-click or Delete to remove"
        )
        root.addWidget(hint)

        self.canvas = LayoutCanvas()
        self.canvas.rows, self.canvas.cols = layout.rows, layout.cols
        self.canvas.camera_names = dict(cameras)
        self.canvas.items = [
            (QRect(c, r, cs, rs), cam)
            for (r, c, rs, cs), cam in zip(layout.views, layout.cameras + [0] * MAX_VIEWS)
        ]
        root.addWidget(self.canvas, stretch=1)

        tools = QHBoxLayout()
        self.combo_camera = QComboBox()
        self.combo_camera.addItem("None (Empty View)", 0)
        for cid, cname in cameras:
            self.combo_camera.addItem(f"CH{cid:02d}: {cname}", cid)
        cam_form = QFormLayout()
        cam_form.addRow("Camera in selected view:", self.combo_camera)
        tools.addLayout(cam_form)
        tools.addStretch()
        self.lbl_count = QLabel()
        tools.addWidget(self.lbl_count)
        btn_fill = QPushButton("Fill Empty Cells")
        btn_clear = QPushButton("Clear All")
        tools.addWidget(btn_fill)
        tools.addWidget(btn_clear)
        root.addLayout(tools)

        buttons = QHBoxLayout()
        buttons.addStretch()
        btn_cancel = QPushButton("Cancel")
        self.btn_save = QPushButton("Save Layout")
        self.btn_save.setObjectName("primaryBtn")
        buttons.addWidget(btn_cancel)
        buttons.addWidget(self.btn_save)
        root.addLayout(buttons)
        for btn in (btn_fill, btn_clear, btn_cancel, self.btn_save):
            btn.setAutoDefault(False)

        self.spin_cols.valueChanged.connect(self._on_grid_changed)
        self.spin_rows.valueChanged.connect(self._on_grid_changed)
        self.combo_camera.activated.connect(
            lambda _i: self.canvas.set_selected_camera(self.combo_camera.currentData())
        )
        self.canvas.selection_changed.connect(self._sync_camera_combo)
        self.canvas.views_changed.connect(self._sync_count)
        self.canvas.limit_reached.connect(
            lambda: self.lbl_count.setText(f"Maximum of {MAX_VIEWS} views reached")
        )
        btn_fill.clicked.connect(self.canvas.fill_empty)
        btn_clear.clicked.connect(self.canvas.clear)
        btn_cancel.clicked.connect(self.reject)
        self.btn_save.clicked.connect(self._on_save)

        self._sync_count()
        self._sync_camera_combo()

    def _on_grid_changed(self):
        self.canvas.set_grid(self.spin_rows.value(), self.spin_cols.value())

    def _sync_count(self):
        count = len(self.canvas.items)
        self.lbl_count.setText(f"{count}/{MAX_VIEWS} views")
        self.btn_save.setEnabled(count > 0)

    def _sync_camera_combo(self):
        index = self.canvas.selected
        has_selection = 0 <= index < len(self.canvas.items)
        self.combo_camera.setEnabled(has_selection)
        cam = self.canvas.items[index][1] if has_selection else 0
        self.combo_camera.setCurrentIndex(max(0, self.combo_camera.findData(cam)))

    def _on_save(self):
        items = sorted(self.canvas.items, key=lambda it: (it[0].y(), it[0].x()))
        out = self.result_layout
        out.name = self.edit_name.text().strip() or "Custom"
        out.rows, out.cols = self.canvas.rows, self.canvas.cols
        out.views = [[r.y(), r.x(), r.height(), r.width()] for r, _c in items]
        out.cameras = ([c for _r, c in items] + [0] * MAX_VIEWS)[:MAX_VIEWS]
        self.accept()
