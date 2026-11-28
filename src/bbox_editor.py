"""
Bounding Box Editor
-------------------
A PyQt6 GUI tool for reviewing and editing bounding boxes stored in a CSV file.

CSV format expected:
  image_path, x1, y1, x2, y2, [label_col_optional], ...

Usage:
  python bbox_editor.py [path/to/file.csv]
"""

import sys
import math
import datetime
from pathlib import Path

import polars as pl
from PyQt6.QtWidgets import (
  QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
  QPushButton, QLabel, QFileDialog, QGraphicsView, QGraphicsScene,
  QGraphicsRectItem, QGraphicsEllipseItem, QGraphicsItem,
  QStatusBar, QToolBar, QSizePolicy, QMessageBox, QComboBox,
  QFrame, QSplitter, QScrollArea,
)
from PyQt6.QtCore import (
  Qt, QRectF, QPointF, pyqtSignal, QObject
)
from PyQt6.QtGui import (
  QPen, QBrush, QColor, QPixmap, QImage, QPainter, QIcon,
  QKeySequence, QAction, QFont,
)

# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # 
# Constants
HANDLE_SIZE = 10      # diameter of corner drag handles
HANDLE_HALF = HANDLE_SIZE / 2
MIN_BOX_SIZE = 5      # minimum width/height of a bounding box in pixels

COLOR_GOOD   = QColor(0, 220, 80)  # green
COLOR_BAD  = QColor(220, 50, 50)   # red
COLOR_SELECT = QColor(255, 215, 0)   # gold highlight when selected
ALPHA_FILL   = 25          # fill transparency (0-255)
HANDLE_COLOR = QColor(255, 255, 255)
HANDLE_BORDER = QColor(60, 60, 60)

NUMERIC_TYPES = (
  pl.Int8, pl.Int16, pl.Int32, pl.Int64,
  pl.Float32, pl.Float64,
  pl.UInt8, pl.UInt16, pl.UInt32, pl.UInt64,
)


# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # 
# Corner handle item
class HandleItem(QGraphicsEllipseItem):
  """Small draggable circle at a corner of a BBoxItem."""

  def __init__(self, corner: str, parent: "BBoxItem"):
    super().__init__(-HANDLE_HALF, -HANDLE_HALF, HANDLE_SIZE, HANDLE_SIZE, parent)
    self.corner = corner      # 'tl', 'tr', 'bl', 'br'
    self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, False)
    self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsScenePositionChanges, True)
    self.setCursor(Qt.CursorShape.SizeFDiagCursor if corner in ('tl', 'br')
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
      # pos in parent (BBoxItem) coordinates
      new_pos = event.scenePos()
      self.parentItem().resize_from_handle(self.corner, new_pos)
      event.accept()

  def mouseReleaseEvent(self, event):
    self._dragging = False
    event.accept()


class BBoxItem(QGraphicsRectItem):
  """
  An interactive bounding box drawn on the scene.
  Supports:
    - drag to move (click inside body)
    - corner handles to resize
    - good/bad state toggled by double-click
  """

  def __init__(self, rect: QRectF, good: bool, row_index: int, scene_ref):
    super().__init__(rect)
    self.row_index = row_index    # index into the DataFrame rows for this image
    self.good = good
    self._scene_ref = scene_ref
    self._selected = False

    self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, True)
    self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
    self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges, True)
    self.setAcceptHoverEvents(True)
    self.setCursor(Qt.CursorShape.SizeAllCursor)
    self.setZValue(1)

    # Corner handles (created as children so they move with box)
    self._handles: dict[str, HandleItem] = {}
    for corner in ('tl', 'tr', 'bl', 'br'):
      h = HandleItem(corner, self)
      h.setVisible(False)
      self._handles[corner] = h

    self._update_appearance()
    self._place_handles()

  def _update_appearance(self):
    color = [COLOR_BAD, COLOR_GOOD][self.good]
    pen = QPen(color, 2)

    if self._selected:
      pen = QPen(COLOR_SELECT, 2, Qt.PenStyle.DashLine)
    self.setPen(pen)

    fill = QColor(color)
    fill.setAlpha(ALPHA_FILL)
    self.setBrush(QBrush(fill))

  def _place_handles(self):
    r = self.rect()
    positions = {
      'tl': QPointF(r.left(),  r.top()),
      'tr': QPointF(r.right(), r.top()),
      'bl': QPointF(r.left(),  r.bottom()),
      'br': QPointF(r.right(), r.bottom()),
    }
    for corner, pos in positions.items():
      self._handles[corner].setPos(pos)

  def set_selected_visual(self, selected: bool):
    self._selected = selected
    self._update_appearance()
    for h in self._handles.values():
      h.setVisible(selected)

  def resize_from_handle(self, corner: str, scene_pos: QPointF):
    local = self.mapFromScene(scene_pos)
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
    if new_r.width() < MIN_BOX_SIZE:
      new_r.setWidth(MIN_BOX_SIZE)
    if new_r.height() < MIN_BOX_SIZE:
      new_r.setHeight(MIN_BOX_SIZE)

    self.setRect(new_r)
    self._place_handles()
    self._scene_ref.on_box_changed(self)

  def hoverEnterEvent(self, event):
    self.set_selected_visual(True)
    super().hoverEnterEvent(event)

  def hoverLeaveEvent(self, event):
    if not self.isSelected():
      self.set_selected_visual(False)
    super().hoverLeaveEvent(event)

  def mouseDoubleClickEvent(self, event):
    """Toggle good/bad"""
    self.good = not self.good
    self._update_appearance()
    self._scene_ref.on_box_changed(self)
    event.accept()

  def itemChange(self, change, value):
    if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
      self._place_handles()
      self._scene_ref.on_box_changed(self)
    if change == QGraphicsItem.GraphicsItemChange.ItemSelectedHasChanged:
      self.set_selected_visual(bool(value))
    return super().itemChange(change, value)

  @property
  def scene_rect(self) -> QRectF:
    """box rect in scene coordinates."""
    return QRectF(
      self.mapToScene(self.rect().topLeft()),
      self.mapToScene(self.rect().bottomRight())
    ).normalized()


# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # 
# Custom scene
class BBoxScene(QGraphicsScene):
  box_changed = pyqtSignal()

  def on_box_changed(self, item: BBoxItem):
    self.box_changed.emit()


# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # 
# Main window
class BBoxEditor(QMainWindow):
  def __init__(self, csv_path: str | None = None):
    super().__init__()
    self.setWindowTitle("Bounding Box Editor")
    self.resize(1280, 800)

    # State
    self._df: pl.DataFrame | None = None
    self._csv_path: Path | None = None
    self._image_paths: list[str] = []
    self._current_idx: int = 0
    self._bbox_items: list[BBoxItem] = []
    self._col_x1 = self._col_y1 = self._col_x2 = self._col_y2 = ""
    self._col_label = ""
    self._col_image = ""
    self._scale = 1.0

    self._build_ui()
    self._build_toolbar()
    self._build_statusbar()

    if csv_path:
      self._load_csv(csv_path)

  # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # 
  # UI construction
  def _build_ui(self):
    central = QWidget()
    self.setCentralWidget(central)
    root = QVBoxLayout(central)
    root.setContentsMargins(0, 0, 0, 0)
    root.setSpacing(0)

    # Scene + view
    self._scene = BBoxScene(self)
    self._scene.box_changed.connect(self._on_box_changed)

    self._view = QGraphicsView(self._scene)
    self._view.setRenderHint(QPainter.RenderHint.Antialiasing)
    self._view.setDragMode(QGraphicsView.DragMode.NoDrag)
    self._view.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
    self._view.setStyleSheet("background: #1e1e1e; border: none;")

    root.addWidget(self._view, stretch=1)

    btn_style = """
      QPushButton {
        background: #3c3c3c; color: #ddd; border: 1px solid #555;
        border-radius: 4px; padding: 4px 18px; font-size: 13px;
      }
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
    self._lbl_counter.setStyleSheet("color: #888; font-size: 12px; min-width: 70px;")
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

    self._lbl_hint = QLabel("  Double-click a box to toggle Good/Bad  |  Drag corners to resize  |  Drag body to move")
    self._lbl_hint.setStyleSheet("color: #666; font-size: 11px;")
    tb.addWidget(self._lbl_hint)

  def _build_statusbar(self):
    sb = QStatusBar()
    sb.setStyleSheet("background: #1a1a1a; color: #777; font-size: 11px;")
    self.setStatusBar(sb)
    self._status = sb

  # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # 
  # CSV loading
  def _open_csv_dialog(self):
    path, _ = QFileDialog.getOpenFileName(
      self, "Open CSV", "", "CSV files (*.csv);;All files (*)"
    )
    if path:
      self._load_csv(path)

  def _load_csv(self, path: str):
    try:
      df = pl.read_csv(path)
    except Exception as e:
      QMessageBox.critical(self, "Error", f"Could not read CSV:\n{e}")
      return

    cols = df.columns
    if len(cols) < 5:
      QMessageBox.critical(self, "Error",
        "CSV must have at least 5 columns: image_path, x1, y1, x2, y2")
      return

    self._csv_path = Path(path)
    self._df = df

    # Heuristic column detection
    self._col_image = cols[0]
    # Find bbox columns: look for x1/y1/x2/y2 or first four numeric cols after image
    bbox_cols = self._detect_bbox_columns(cols[1:5])
    if bbox_cols is None:
      QMessageBox.critical(self, "Error",
        "Could not identify bounding box columns. "
        "Expected columns named like x1,y1,x2,y2 or xmin,ymin,xmax,ymax.")
      return
    self._col_x1, self._col_y1, self._col_x2, self._col_y2 = bbox_cols

    self._col_label = self._detect_label_column(cols)

    # Ensure label column exists; if not, add it defaulting to 'good'
    if self._col_label not in self._df.columns:
      self._col_label = "label"
      self._df = self._df.with_columns(pl.lit("good").alias(self._col_label))

    self._df = self._df.with_columns(
      pl.col(*bbox_cols).cast(pl.Float64)
    ).with_row_index("__row_id__")

    self._image_paths = self._df[self._col_image].unique(maintain_order=True).to_list()
    self._current_idx = 0
    self._load_current_image()
    self._status.showMessage(f"Loaded: {path}  |  {len(self._image_paths)} unique images")

  def _detect_bbox_columns(self, cols: list[str]) -> tuple | None:
    lower = [c.lower() for c in cols]
    candidates = [
      ('x1','y1','x2','y2'),
      ('xmin','ymin','xmax','ymax'),
      ('left','top','right','bottom'),
      ('x_min','y_min','x_max','y_max'),
    ]
    for combo in candidates:
      if all(c in lower for c in combo):
        idx = [lower.index(c) for c in combo]
        return tuple(cols[i] for i in idx)
    # Fall back: take first four non-image columns that are numeric
    numeric_cols = [c for c in cols if self._df[c].dtype in NUMERIC_TYPES]
    if len(numeric_cols) >= 4:
      return tuple(numeric_cols[:4])
    return None

  def _detect_label_column(self, cols: list[str]) -> str:
    lower_map = {c.lower(): c for c in cols}
    for name in ('label', 'good', 'status', 'class', 'category', 'type'):
      if name in lower_map:
        return lower_map[name]
    return "label"   # will be created if absent

  # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # 
  # Image navigation
  def _prev_image(self):
    if self._current_idx > 0:
      self._current_idx -= 1
      self._load_current_image()

  def _next_image(self):
    if self._current_idx < len(self._image_paths) - 1:
      self._current_idx += 1
      self._load_current_image()
  
  @property
  def img_path(self):
    return self._image_paths[self._current_idx]
  

  @property
  def _row_f(self):     return pl.col(self._col_image) == self.img_path

  @property
  def img_rows(self):   return self._df.filter( self._row_f)

  @property
  def other_rows(self): return self._df.filter(~self._row_f)


  def _load_current_image(self):
    if not self._image_paths:
      return

    self._scene.clear()
    self._bbox_items.clear()

    # Load image itself
    pixmap = QPixmap(self.img_path)
    if pixmap.isNull():
      self._scene.addText(f"Could not load image:\n{self.img_path}")
      self._lbl_image.setText(f"[missing] {self.img_path}")
    else:
      self._scene.addPixmap(pixmap)
      self._scene.setSceneRect(pixmap.rect().toRectF())

    # Draw boxes for this image
    for i, row in enumerate(self.img_rows.iter_rows(named=True)):
      try:
        x1 = float(row[self._col_x1])
        y1 = float(row[self._col_y1])
        x2 = float(row[self._col_x2])
        y2 = float(row[self._col_y2])
      except (KeyError, TypeError, ValueError):
        cols = [self._col_x1, self._col_y1, self._col_x2, self._col_y2]
        # TODO: Check that this way of multiple indexing works...
        self._status.showMessage(f"ERROR: non-numeric values in box coords: {row[cols]}")
        continue

      label_val = str(row.get(self._col_label, "good")).strip().lower()
      good = label_val not in ("bad", "false", "0", "no")

      # global row index in the full df
      global_idx = self.img_rows.with_row_index("__i__").filter(pl.col("__i__") == i)

      bbox = BBoxItem(QRectF(x1, y1, x2 - x1, y2 - y1), good, global_idx, self._scene)
      self._scene.addItem(bbox)
      self._bbox_items.append(bbox)

    # Fit view
    self._view.fitInView(self._scene.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

    n = len(self._image_paths)
    self._lbl_counter.setText(f"{self._current_idx + 1} / {n}")
    self._lbl_image.setText(str(self.img_path))
    self._btn_prev.setEnabled(self._current_idx > 0)
    self._btn_next.setEnabled(self._current_idx < n - 1)

  # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # 
  # Sync changes back to DataFrame
  def _on_box_changed(self):
    if self._df is None or not self._bbox_items:
      return

    img_path = self._image_paths[self._current_idx]
    rects = [b.scene_rect() for b in self._bbox_items]

    new_rows = self.img_rows.with_columns(
      pl.Series(self._col_x1, [r.left()   for r in rects]),
      pl.Series(self._col_y1, [r.top()    for r in rects]),
      pl.Series(self._col_x2, [r.right()  for r in rects]),
      pl.Series(self._col_y2, [r.bottom() for r in rects]),
      pl.Series(self._col_label, ["good" if b.good else "bad" for b in self._bbox_items]),
    )
    self._df = pl.concat([self.other_rows, new_rows]).sort("__row_id__")

  def _save_csv(self):
    if self._df is None:
      QMessageBox.information(self, "Nothing to save", "No data loaded.")
      return

    # Flush current image edits first
    self._on_box_changed()

    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    stem = self._csv_path.stem
    out_path = self._csv_path.parent / f"{stem}_{ts}.csv"

    try:
      self._df.write_csv(out_path)
      self._status.showMessage(f"Saved: {out_path}", 6000)
      QMessageBox.information(self, "Saved", f"CSV written to:\n{out_path}")
    except Exception as e:
      QMessageBox.critical(self, "Save failed", str(e))

  def keyPressEvent(self, event):
    key = event.key()
    if    key == Qt.Key.Key_Left:   self._prev_image()
    elif  key == Qt.Key.Key_Right:  self._next_image()
    else: super().keyPressEvent(event)

  def resizeEvent(self, event):
    super().resizeEvent(event)
    if self._scene.items():
      self._view.fitInView(self._scene.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)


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

  csv_arg = sys.argv[1] if len(sys.argv) > 1 else None
  window = BBoxEditor(csv_arg)
  window.show()
  sys.exit(app.exec())


if __name__ == "__main__":
  main()
