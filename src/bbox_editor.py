"""
Bounding Box Editor
-------------------
A PyQt6 tool for creating and editing bounding boxes stored in a CSV file.

CSV format:
  image_path, x1, y1, x2, y2 [, label] [, anything else]

* A row with an image path and empty coordinates means "this image has no
  boxes yet".  An image-only CSV (just an image_path column) is fine; the
  coordinate and label columns are created for you.
* An image may appear on many rows (one row per box).

Usage:
  python bbox_editor.py [path/to/file.csv]
"""

import sys, json, math
import datetime
from pathlib import Path

import polars as pl
from PyQt6.QtWidgets import (
  QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
  QPushButton, QLabel, QFileDialog, QGraphicsView, QGraphicsScene,
  QGraphicsRectItem, QGraphicsEllipseItem, QGraphicsItem,
  QStatusBar, QToolBar, QSizePolicy, QMessageBox,
)
from PyQt6.QtCore import Qt, QRectF, QPointF, QTimer, pyqtSignal
from PyQt6.QtGui import (
  QPen, QBrush, QColor, QPixmap, QPainter, QKeySequence, QAction,
  QTransform, QPalette,
)

# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # 
# Constants
ROW_ID = "__row_id__"   # internal column; dropped before saving
HANDLE_SIZE = 10      # on-screen diameter of corner handles, in pixels
MIN_BOX_SIZE = 5      # minimum box width/height in image pixels
MAX_ZOOM = 40         # factor relative to full-window size

DATA_DIR = Path(__file__).parent.parent / "data"
LATEST_CSV = DATA_DIR / "image_data.csv"
CONFIG_JSON = DATA_DIR / "config.json"

COLOR_GOOD = QColor(0, 220, 80)
COLOR_BAD = QColor(220, 50, 50)
COLOR_DRAW = QColor(255, 215, 0)    # rubber band while drawing a new box
ALPHA_FILL = 25
HANDLE_COLOR = QColor(255, 255, 255)
HANDLE_BORDER = QColor(60, 60, 60)

BBOX_NAME_SETS = [
  ("x1", "y1", "x2", "y2"),
  ("xmin", "ymin", "xmax", "ymax"),
  ("x_min", "y_min", "x_max", "y_max"),
  ("left", "top", "right", "bottom"),
]
# Deliberately NOT 'class' or 'type': those usually hold object categories,
# and we overwrite this column with "good"/"bad".
LABEL_NAMES = ("label", "status", "quality", "good")
BAD_VALUES = ("bad", "false", "0", "no")


def snap_val(v: float) -> int:
  return math.floor(v + 0.5)       # round-half-up, not Python's banker's rounding

def snap(p: QPointF) -> QPointF:
  return QPointF(snap_val(p.x()), snap_val(p.y()))

# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # 
# Corner handle
class HandleItem(QGraphicsEllipseItem):
  """Draggable circle at a box corner. Constant size on screen at any zoom."""

  def __init__(self, corner: str, parent: "BBoxItem"):
    h = HANDLE_SIZE / 2
    super().__init__(-h, -h, HANDLE_SIZE, HANDLE_SIZE, parent)
    self.corner = corner  # 'tl', 'tr', 'bl', 'br'
    self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
    self.setCursor(Qt.CursorShape.SizeFDiagCursor if corner in ("tl", "br")
             else Qt.CursorShape.SizeBDiagCursor)
    self.setBrush(QBrush(HANDLE_COLOR))
    self.setPen(QPen(HANDLE_BORDER, 1))
    self.setZValue(10)
    self._dragging = False

  def mousePressEvent(self, event):
    if event.button() == Qt.MouseButton.LeftButton:
      self._dragging = True
      event.accept()

  def mouseMoveEvent(self, event):
    if self._dragging:
      self.parentItem().resize_from_handle(self.corner, event.scenePos())
      event.accept()

  def mouseReleaseEvent(self, event):
    self._dragging = False
    event.accept()


class BBoxItem(QGraphicsRectItem):
  """
  Interactive box.
    * click to select (selected boxes show corner handles)
    * drag the body to move, drag a handle to resize
    * double-click to toggle good/bad
  Outline is always green (good) or red (bad); selection just thickens it.
  """

  def __init__(self, rect: QRectF, good: bool, row_id: int):
    super().__init__(rect)
    self.row_id = row_id
    self.good = good

    self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, True)
    self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
    self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges, True)
    self.setCursor(Qt.CursorShape.SizeAllCursor)
    self.update_z()

    # Corner handles (created as children so they move with box)
    self._handles: dict[str, HandleItem] = {}
    for corner in ('tl', 'tr', 'bl', 'br'):
      h = HandleItem(corner, self)
      h.setVisible(False)
      self._handles[corner] = h

    self._update_appearance()
    self._place_handles()

  def grow(self, dw: float, dh: float):
    """Resize by (dw, dh) pixels, anchored at the top-left corner."""
    r = self.rect()
    bounds = self.scene().sceneRect()
    tl = self.mapToScene(r.topLeft())
    w = min(max(r.width() + dw, MIN_BOX_SIZE), bounds.right() - tl.x())
    h = min(max(r.height() + dh, MIN_BOX_SIZE), bounds.bottom() - tl.y())
    self.setRect(QRectF(r.left(), r.top(), w, h))
    self._place_handles()
    self.update_z()          # area changed, so stacking order may too

  def update_z(self):
    # Smaller area -> higher z, so small boxes are never hidden behind big ones.
    # Stays in (0, 1], above the image (z=0) and below the rubber band (z=20).
    r = self.rect()
    self.setZValue(1.0 / (1.0 + r.width() * r.height()))

  def _update_appearance(self):
    color = COLOR_GOOD if self.good else COLOR_BAD
    pen = QPen(color, 3 if self.isSelected() else 2)
    pen.setCosmetic(True)  # constant on-screen width regardless of zoom
    self.setPen(pen)

    fill = QColor(color)
    fill.setAlpha(ALPHA_FILL)
    self.setBrush(QBrush(fill))

  def _place_handles(self):
    r = self.rect()
    spots = {
      "tl": r.topLeft(), "tr": r.topRight(),
      "bl": r.bottomLeft(), "br": r.bottomRight(),
    }
    for corner, pos in spots.items():
      self._handles[corner].setPos(pos)

  def toggle_good(self):
    self.good = not self.good
    self._update_appearance()

  def resize_from_handle(self, corner: str, scene_pos: QPointF):
    # Keep the dragged corner inside the image.
    bounds = self.scene().sceneRect()
    x = min(max(snap_val(scene_pos.x()), bounds.left()), bounds.right())
    y = min(max(snap_val(scene_pos.y()), bounds.top()), bounds.bottom())
    local = self.mapFromScene(QPointF(x, y))

    r = self.rect()
    if corner == 'tl':
      new_r = QRectF(local, r.bottomRight())
    elif corner == 'tr':
      new_r = QRectF(QPointF(r.left(), local.y()), QPointF(local.x(), r.bottom()))
    elif corner == 'bl':
      new_r = QRectF(QPointF(local.x(), r.top()), QPointF(r.right(), local.y()))
    elif corner == 'br':
      new_r = QRectF(r.topLeft(), local)
    else:
      raise ValueError(
        f"corner '{corner}' not recognized. Accepted values are 'tl', 'tr', 'bl', 'br'")

    # Enforce minimum size (normalized)
    new_r = new_r.normalized()
    new_r.setWidth(max(new_r.width(), MIN_BOX_SIZE))
    new_r.setHeight(max(new_r.height(), MIN_BOX_SIZE))
    self.setRect(new_r)
    self.update_z()
    self._place_handles()

  def mouseDoubleClickEvent(self, event):
    self.toggle_good()
    event.accept()

  def itemChange(self, change, value):
    if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
      # Keep the whole box inside the image while moving.
      bounds = self.scene().sceneRect()
      r = self.rect()
      x = snap_val(value.x() + r.left()) - r.left()
      y = snap_val(value.y() + r.top()) - r.top()
      x = min(max(x, bounds.left() - r.left()), bounds.right() - r.right())
      y = min(max(y, bounds.top() - r.top()), bounds.bottom() - r.bottom())
      return QPointF(x, y)
    if change == QGraphicsItem.GraphicsItemChange.ItemSelectedHasChanged:
      self._update_appearance()
      for handle in self._handles.values():
        handle.setVisible(bool(value))
    return super().itemChange(change, value)

  @property
  def scene_rect(self) -> QRectF:
    return self.mapRectToScene(self.rect()).normalized()


# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # 
# Scene: drag on empty image area to draw a new box
class BBoxScene(QGraphicsScene):
  box_drawn = pyqtSignal(QRectF)
  wheel_step = pyqtSignal(int)
  zoom_step = pyqtSignal(float)

  def __init__(self, parent=None):
    super().__init__(parent)
    self.bg_item = None      # the image pixmap item, if one is loaded
    self._draw_start = None
    self._rubber = None
    self._wheel_accum = 0

  def wheelEvent(self, event):
    # Leave Ctrl+wheel alone so it stays free for zooming later.
    if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
      self.zoom_step.emit(1.25 ** (event.delta() / 120))   # smooth for trackpads too
      event.accept()
      return

    # One physical notch is 120 units. Trackpads and smooth-scroll mice send
    # many small deltas, so accumulate and step once per full notch.
    self._wheel_accum += event.delta()
    while abs(self._wheel_accum) >= 120:
      step = 1 if self._wheel_accum > 0 else -1     # wheel up = next
      self._wheel_accum -= 120 * step
      self.wheel_step.emit(step)
    event.accept()

  def mousePressEvent(self, event):
    on_background = (
      self.bg_item is not None
      and self.itemAt(event.scenePos(), QTransform()) is self.bg_item
    )
    force_draw = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
    if (
      event.button() == Qt.MouseButton.LeftButton
      and self.bg_item is not None
      and (on_background or force_draw)
    ):
      self.clearSelection()
      self._draw_start = snap(event.scenePos())
      self._rubber = QGraphicsRectItem(QRectF(self._draw_start, self._draw_start))
      pen = QPen(COLOR_DRAW, 2, Qt.PenStyle.DashLine)
      pen.setCosmetic(True)
      self._rubber.setPen(pen)
      self._rubber.setZValue(20)
      self.addItem(self._rubber)
      event.accept()
      return
    super().mousePressEvent(event)

  def mouseMoveEvent(self, event):
    if self._rubber is not None:
      rect = QRectF(self._draw_start, snap(event.scenePos())).normalized()
      self._rubber.setRect(rect.intersected(self.sceneRect()))
      event.accept()
      return
    super().mouseMoveEvent(event)

  def mouseReleaseEvent(self, event):
    if self._rubber is not None and event.button() == Qt.MouseButton.LeftButton:
      rect = self._rubber.rect()
      self.removeItem(self._rubber)
      self._rubber = None
      self._draw_start = None
      if rect.width() >= MIN_BOX_SIZE and rect.height() >= MIN_BOX_SIZE:
        self.box_drawn.emit(rect)
      event.accept()
      return
    super().mouseReleaseEvent(event)


# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # 
# Needed for panning while zoomed
class BBoxView(QGraphicsView):
  resized = pyqtSignal()

  def __init__(self, scene):
    super().__init__(scene)
    self._pan_last = None

  def resizeEvent(self, e):
    super().resizeEvent(e)
    self.resized.emit()

  def mousePressEvent(self, e):
    if e.button() == Qt.MouseButton.RightButton:
      self._pan_last = e.position()
      self.setCursor(Qt.CursorShape.ClosedHandCursor)
      e.accept()
      return
    super().mousePressEvent(e)

  def mouseMoveEvent(self, e):
    if self._pan_last is not None:
      d = e.position() - self._pan_last
      self._pan_last = e.position()
      h, v = self.horizontalScrollBar(), self.verticalScrollBar()
      h.setValue(h.value() - round(d.x()))
      v.setValue(v.value() - round(d.y()))
      e.accept()
      return
    super().mouseMoveEvent(e)

  def mouseReleaseEvent(self, e):
    if e.button() == Qt.MouseButton.RightButton and self._pan_last is not None:
      self._pan_last = None
      self.unsetCursor()
      e.accept()
      return
    super().mouseReleaseEvent(e)


# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # 
# Main window
class BBoxEditor(QMainWindow):
  def __init__(self, config_path: Path = CONFIG_JSON):
    super().__init__()
    self.setWindowTitle("Bounding Box Editor")
    self.resize(1920, 1080)

    with open(config_path, "r") as fp:
      config = json.load(fp)

    # Load config variables
    self.img_root:  Path = Path(config.get("IMG_ROOT") or DATA_DIR)
    self._csv_path: Path = Path(config.get("CSV_PATH") or LATEST_CSV)
    self._col_image: str =      config.get("COL_IMAGE", "Filename")
    self.DEBUG:     bool = bool(config.get("DEBUG", False))

    # img_root needs to exist, or we can't load images.
    assert self.img_root.exists(), f"image root '{self.img_root}' not found"

    # Initialize the things that would get created in _load_csv
    self._df: pl.DataFrame | None = None
    self._image_paths: list[str] = []
    self._image_order: dict[str, int] = {}
    self._current_idx = 0
    self._bbox_items: list[BBoxItem] = []
    self._next_row_id = 0
    self._int_coords = False   # were the coords integers in the source CSV?

    self._col_x1 = self._col_y1 = self._col_x2 = self._col_y2 = ""
    self._col_label = ""

    self._build_ui()
    self._build_toolbar()
    self._build_shortcuts()
    self._status = QStatusBar()
    self._status.setStyleSheet("background: #1a1a1a; color: #777; font-size: 11px;")
    self.setStatusBar(self._status)

    # If csv_path doesn't exist, we can always load it from the dialog.
    if self._csv_path.exists():
      self._load_csv(str(self._csv_path))


  # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # 
  def _build_ui(self):
    central = QWidget()
    self.setCentralWidget(central)
    root = QVBoxLayout(central)
    root.setContentsMargins(0, 0, 0, 0)
    root.setSpacing(0)

    # Scene + view
    self._scene = BBoxScene(self)
    self._scene.box_drawn.connect(self._add_box)
    self._scene.wheel_step.connect(self._on_wheel_step)

    self._view = BBoxView(self._scene)
    self._view.setRenderHint(QPainter.RenderHint.Antialiasing)
    self._view.setDragMode(QGraphicsView.DragMode.NoDrag)
    self._view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    self._view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    self._view.setStyleSheet("background: #1e1e1e; border: none;")
    self._view.resized.connect(self._fit)

    self._zoomed = False
    self._view.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
    self._scene.zoom_step.connect(self._on_zoom)

    root.addWidget(self._view, stretch=1)

    btn_style = """
      QPushButton { background: #3c3c3c; color: #ddd; border: 1px solid #555;
              border-radius: 4px; padding: 4px 18px; font-size: 13px; }
      QPushButton:hover { background: #505050; }
      QPushButton:pressed { background: #666; }
      QPushButton:disabled { color: #666; }
    """
    self._btn_prev = QPushButton("◀  Prev")
    self._btn_next = QPushButton("Next  ▶")
    self._btn_prev.setStyleSheet(btn_style)
    self._btn_next.setStyleSheet(btn_style)
    self._btn_prev.clicked.connect(self._prev_image)
    self._btn_next.clicked.connect(self._next_image)

    self._lbl_image = QLabel("No file loaded")
    self._lbl_image.setStyleSheet("color: #aaa; font-size: 12px;")
    self._lbl_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
    self._lbl_image.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    self._lbl_counter = QLabel("")
    self._lbl_counter.setStyleSheet("color: #888; font-size: 12px; min-width: 150px;")
    self._lbl_counter.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    # Bottom controls
    bar = QWidget()
    bar.setStyleSheet("background: #2d2d2d; border-top: 1px solid #444;")
    bar.setFixedHeight(52)
    hl = QHBoxLayout(bar)
    hl.setContentsMargins(12, 6, 12, 6)
    hl.setSpacing(10)

    hl.addWidget(self._btn_prev)
    hl.addWidget(self._btn_next)
    hl.addWidget(self._lbl_image)
    hl.addWidget(self._lbl_counter)

    root.addWidget(bar)

  def _build_toolbar(self):
    tb = QToolBar("Main")
    tb.setMovable(False)
    tb.setStyleSheet("""
      QToolBar { background: #252525; border-bottom: 1px solid #444; spacing: 4px; padding: 4px 8px; }
      QToolButton { color: #ccc; background: transparent; border: 1px solid transparent;
              border-radius: 4px; padding: 4px 10px; font-size: 12px; }
      QToolButton:hover { background: #3a3a3a; border-color: #555; }
    """)
    self.addToolBar(tb)

    act_open = QAction("📂  Open CSV", self)
    act_open.setShortcut(QKeySequence("Ctrl+O"))
    act_open.triggered.connect(self._open_csv_dialog)
    tb.addAction(act_open)

    act_save = QAction("💾  Save CSV", self)
    act_save.setShortcut(QKeySequence("Ctrl+S"))
    act_save.triggered.connect(self._save_csv)
    tb.addAction(act_save)

    tb.addSeparator()

    act_delete = QAction("🗑  Delete box", self)
    act_delete.setShortcuts([QKeySequence("Delete"), QKeySequence("Backspace")])
    act_delete.triggered.connect(self._delete_selected)
    tb.addAction(act_delete)

    tb.addSeparator()
    hint = QLabel("  Drag on empty image to add a box  |  Click to select  |  "
            "Drag corners to resize  |  Double-click to toggle good/bad")
    hint.setStyleSheet("color: #666; font-size: 11px;")
    tb.addWidget(hint)

  def _build_shortcuts(self):
    quit_act = QAction(self)
    quit_act.setShortcut(QKeySequence("Ctrl+Q"))
    quit_act.triggered.connect(self.close)
    self.addAction(quit_act)

    fit_act = QAction(self)
    fit_act.setShortcut(QKeySequence("Ctrl+0"))
    fit_act.triggered.connect(self._fit)
    self.addAction(fit_act)

    # QActions with window-wide shortcuts work regardless of which widget has focus.
    for seq, fn in (("Ctl+Left", self._prev_image), ("Ctl+Right", self._next_image)):
      act = QAction(self)
      act.setShortcut(QKeySequence(seq))
      act.triggered.connect(fn)
      self.addAction(act)

    for seq, dx, dy in (("Left", -1, 0), ("Right", 1, 0), ("Up", 0, -1), ("Down", 0, 1)):
      act = QAction(self)
      act.setShortcut(QKeySequence(seq))
      act.triggered.connect( lambda checked=False, dx=dx, dy=dy: self._move_selected(dx, dy) )
      self.addAction(act)

      big_act = QAction(self)
      big_act.setShortcut(QKeySequence(f"Shift+{seq}"))
      big_act.triggered.connect( lambda checked=False, dx=dx, dy=dy: self._move_selected(10*dx, 10*dy) )
      self.addAction(big_act)

    for seq, dw, dh in (("W", 0, -1), ("S", 0, 1), ("A", -1, 0), ("D", 1, 0)):
      act = QAction(self)
      act.setShortcut(QKeySequence(seq))
      act.triggered.connect(lambda checked=False, dw=dw, dh=dh: self._nudge_selected(dw, dh))
      self.addAction(act)

      big_act = QAction(self)
      big_act.setShortcut(QKeySequence(f"Shift+{seq}"))
      big_act.triggered.connect(lambda checked=False, dw=dw, dh=dh: self._nudge_selected(10*dw, 10*dh))
      self.addAction(big_act)


  # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # 
  # CSV loading
  def _open_csv_dialog(self):
    path, _ = QFileDialog.getOpenFileName(
      self, "Open CSV", "", "CSV files (*.csv);;All files (*)")
    if path:
      self._load_csv(path)

  @staticmethod
  def _find_named(cols: list[str], names: tuple) -> tuple | None:
    lower = {c.lower(): c for c in cols}
    if all(n in lower for n in names):
      return tuple(lower[n] for n in names)
    return None

  def _load_csv(self, path: str):
    try:
      df = pl.read_csv(path, ignore_errors=True)
    except Exception as e:
      QMessageBox.critical(self, "Error", f"Could not read CSV:\n{e}")
      return
    if df.width < 1:
      QMessageBox.critical(self, "Error", "CSV has no columns.")
      return

    cols = df.columns

    # --- bbox columns: by name; else a plain 5-column file; else create them
    bbox = None
    for names in BBOX_NAME_SETS:
      bbox = self._find_named(cols[1:], names)
      if bbox:
        break
    if bbox is None:
      bbox = tuple(cols[1:5]) if len(cols) == 5 else ("x1", "y1", "x2", "y2")
    missing = [c for c in bbox if c not in cols]
    int_coords = not missing and all(df[c].dtype.is_integer() for c in bbox)

    try:
      df = df.with_columns(
        [pl.lit(None, dtype=pl.Float64).alias(c) for c in missing]
      ).with_columns(
        pl.col(*bbox).cast(pl.Float64),
        pl.col(self._col_image).cast(pl.String),
      )
    except Exception as e:
      QMessageBox.critical(self, "Error", f"Bounding box columns must be numeric:\n{e}")
      return
    df = df.filter(pl.col(self._col_image).is_not_null())

    # --- label column
    label = next((c for n in LABEL_NAMES for c in cols if c.lower() == n), None)
    if label is None:
      label = "label"
      has_box = pl.all_horizontal(pl.col(*bbox).is_not_null())
      df = df.with_columns(
        pl.when(has_box).then(pl.lit("good")).otherwise(None).alias(label))
    else:
      df = df.with_columns(pl.col(label).cast(pl.String))

    # Drop all columns other than the needed set.
    df = df.select([self._col_image, label] + list(bbox))

    self._df = df.with_row_index(ROW_ID).with_columns(pl.col(ROW_ID).cast(pl.Int64))
    self._next_row_id = self._df.height
    self._csv_path = Path(path)
    self._col_x1, self._col_y1, self._col_x2, self._col_y2 = bbox
    self._col_label = label
    self._int_coords = int_coords

    self._image_paths = self._df[self._col_image].unique(maintain_order=True).to_list()
    self._image_order = {p: i for i, p in enumerate(self._image_paths)}
    self._current_idx = 0
    self._bbox_items = []
    self._show_current_image()
    QTimer.singleShot(0, self._fit)
    self._status.showMessage(
      f"Loaded {path}  |  {len(self._image_paths)} images  |  "
      f"{self._df.drop_nulls(self._col_x1).height} boxes")

  # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # 
  # Keeping the DataFrame in sync with the scene
  def _take_row_id(self) -> int:
    rid = self._next_row_id
    self._next_row_id += 1
    return rid


  @property
  def _current_key(self) -> str:
    return self._image_paths[self._current_idx]

  @property
  def img(self):
    img = self._current_key
    if self.img_root: img = str(self.img_root / img)
    return img


  def _flush_current_image(self):
    """Replace the current image's rows in self._df with what's on screen."""
    if self._df is None or not self._image_paths:
      return
    is_img = pl.col(self._col_image) == self._current_key

    blank = {c: None for c in self._df.columns}
    old_rows = {r[ROW_ID]: r for r in self._df.filter(is_img).iter_rows(named=True)}

    rows = []
    for item in self._bbox_items:
      r = item.scene_rect
      row = dict(old_rows.get(item.row_id, blank))
      row.update({
        self._col_image: self._current_key,
        ROW_ID: item.row_id,
        self._col_x1: r.left(), self._col_y1: r.top(),
        self._col_x2: r.right(), self._col_y2: r.bottom(),
        self._col_label: "good" if item.good else "bad",
      })
      rows.append(row)

    if not rows:   # no boxes: keep the image alive as a coordinate-less row
      rows.append({**blank, self._col_image: self._current_key, ROW_ID: self._take_row_id()})

    new_rows = pl.DataFrame(rows, schema=self._df.schema)

    if self.DEBUG:
      print("FLUSH", self.img, len(self._bbox_items), "items\n",
        new_rows.select(self._col_x1, self._col_y1, self._col_x2, self._col_y2, ROW_ID))

    image_rank = pl.col(self._col_image).replace_strict(
      self._image_order, return_dtype=pl.Int64)
    self._df = (
      pl.concat([self._df.filter(~is_img), new_rows])
      .sort(image_rank, maintain_order=True)
    )


  # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # 
  # Zoom controls
  def _fit(self):
    if self._scene.bg_item is None or self._zoomed: return
    self._view.fitInView(self._scene.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
    self._zoomed = False

  def _fit_scale(self) -> float:
    vp, sr = self._view.viewport().size(), self._scene.sceneRect()
    return min(vp.width() / sr.width(), vp.height() / sr.height())

  def _on_zoom(self, factor: float):
    if self._scene.bg_item is None: return
    fit = self._fit_scale()
    cur = self._view.transform().m11()
    target = min(cur * factor, fit * MAX_ZOOM)
    if target <= fit * 1.01:          # zoomed all the way out: snap back to exact fit
      self._fit()
    else:
      self._view.scale(target / cur, target / cur)
      self._zoomed = True


  # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # 
  # Navigation / display
  def _on_wheel_step(self, step: int):
    if step > 0:  self._prev_image()
    else:         self._next_image()

  def _prev_image(self):
    if self._df is not None and self._current_idx > 0:
      self._flush_current_image()
      self._current_idx -= 1
      self._show_current_image()

  def _next_image(self):
    if self._df is not None and self._current_idx < len(self._image_paths) - 1:
      self._flush_current_image()
      self._current_idx += 1
      self._show_current_image()

  def _resolve_image(self, path: str | Path) -> str:
    p = Path(path)
    if not p.exists() and self._csv_path:
      alt = self._csv_path.parent / p   # try relative to the CSV's folder
      if alt.exists():
        return str(alt)
    return str(p)

  def _show_current_image(self):
    if not self._image_paths: return
    assert self._df is not None

    self._scene.bg_item = None
    self._scene.clear()
    self._bbox_items = []

    pixmap = QPixmap(self._resolve_image(self.img))
    if pixmap.isNull():
      self._scene.addText(f"Could not load image:\n{self.img}")
      self._lbl_image.setText(f"[missing] {self.img}")
    else:
      self._scene.setSceneRect(QRectF(pixmap.rect()))
      self._scene.bg_item = self._scene.addPixmap(pixmap)
      self._lbl_image.setText(str(self.img))

      if self.DEBUG:
        print("SHOW", self.img, "\n",
          self._df.filter(pl.col(self._col_image) == self._current_key)
            .select(self._col_x1, self._col_y1, self._col_x2, self._col_y2, ROW_ID))

      for row in self._df.filter(pl.col(self._col_image) == self._current_key).iter_rows(named=True):
        coords = [row[c] for c in
              (self._col_x1, self._col_y1, self._col_x2, self._col_y2)]
        if any(v is None for v in coords):
          continue            # placeholder row: image, no box
        x1, y1, x2, y2 = coords
        rect = QRectF(QPointF(x1, y1), QPointF(x2, y2)).normalized()
        label = str(row[self._col_label] or "good").strip().lower()
        item = BBoxItem(rect, label not in BAD_VALUES, row[ROW_ID])
        self._scene.addItem(item)
        self._bbox_items.append(item)

    self._view.fitInView(self._scene.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
    self._btn_prev.setEnabled(self._current_idx > 0)
    self._btn_next.setEnabled(self._current_idx < len(self._image_paths) - 1)
    self._update_counter()

  def _update_counter(self):
    n = len(self._bbox_items)
    self._lbl_counter.setText(
      f"{self._current_idx + 1} / {len(self._image_paths)}   ·   "
      f"{n} box{'es' if n != 1 else ''}")


  # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # 
  def _add_box(self, rect: QRectF):
    item = BBoxItem(rect, True, self._take_row_id())   # new boxes start as "good"
    self._scene.addItem(item)
    self._bbox_items.append(item)
    item.setSelected(True)
    self._update_counter()

  def _delete_selected(self):
    for item in [b for b in self._bbox_items if b.isSelected()]:
      self._scene.removeItem(item)
      self._bbox_items.remove(item)
    self._update_counter()

  def _move_selected(self, dx: int, dy: int):
    for item in self._bbox_items:
      if item.isSelected():
        item.moveBy(dx, dy)

  def _nudge_selected(self, dw: int, dh: int):
    for item in self._bbox_items:
      if item.isSelected():
        item.grow(dw, dh)


  # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # 
  def _save_csv(self):
    if self._df is None:
      QMessageBox.information(self, "Nothing to save", "No data loaded.")
      return
    self._flush_current_image()
    assert self._csv_path is not None

    coords = [self._col_x1, self._col_y1, self._col_x2, self._col_y2]
    out = self._df.drop(ROW_ID)
    if self._int_coords:   # source had integer coords: keep that format
      out = out.with_columns(pl.col(*coords).round().cast(pl.Int64))
    else:
      out = out.with_columns(pl.col(*coords).round(2))

    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = self._csv_path.parent / f"{self._csv_path.stem}_{ts}.csv"
    try:
      out.write_csv(out_path)
      self._status.showMessage(f"Saved: {out_path}", 8000)
      QMessageBox.information(self, "Saved", f"CSV written to:\n{out_path}")
    except Exception as e:
      QMessageBox.critical(self, "Save failed", str(e))
      return

    latest = Path(LATEST_CSV)
    if latest.exists():
      latest.unlink()
      latest.symlink_to(out_path)


# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # 
def main():
  app = QApplication(sys.argv)
  app.setStyle("Fusion")

  # Dark palette
  gray = lambda i: QColor(i, i, i)
  from PyQt6.QtGui import QPalette
  palette = QPalette()
  palette.setColor(QPalette.ColorRole.Window,           gray( 30))
  palette.setColor(QPalette.ColorRole.WindowText,       gray(210))
  palette.setColor(QPalette.ColorRole.Base,             gray( 22))
  palette.setColor(QPalette.ColorRole.AlternateBase,    gray( 40))
  palette.setColor(QPalette.ColorRole.Text,             gray(210))
  palette.setColor(QPalette.ColorRole.Button,           gray( 55))
  palette.setColor(QPalette.ColorRole.ButtonText,       gray(210))
  palette.setColor(QPalette.ColorRole.Highlight,        QColor(0, 130, 200))
  palette.setColor(QPalette.ColorRole.HighlightedText,  gray(255))
  app.setPalette(palette)

  config_path = Path(sys.argv[1]) if len(sys.argv) > 1 else CONFIG_JSON
  window = BBoxEditor(config_path)
  window.show()
  sys.exit(app.exec())


if __name__ == "__main__":
  main()
