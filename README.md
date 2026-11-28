# Bounding Box Editor

A lightweight PyQt6 desktop tool for reviewing and editing bounding boxes stored in a CSV file.

## Features

- Loads a CSV and groups rows by image path
- Displays all bounding boxes for the current image
- **Green** boxes = "good", **Red** boxes = "bad"
- **Double-click** a box to toggle good ↔ bad
- **Drag the body** of a box to move it
- **Drag any corner handle** (appears on hover) to resize
- Navigate images with **◀ Prev / Next ▶** buttons or **← →** arrow keys
- **Save CSV** writes a timestamped copy — original is never overwritten
- All edits are held in memory until you save

---

## CSV Format

The tool auto-detects columns, but expects at least 5:

```
image_path, x1, y1, x2, y2 [, label, ...]
```

- **image_path** — absolute or relative path to the image file (first column)
- **x1, y1, x2, y2** — bounding box coordinates in pixels (top-left / bottom-right)
- **label** *(optional)* — `good` or `bad`; if absent a `label` column is added defaulting to `good`

Column name detection is flexible. Recognized variants:
- `x1/y1/x2/y2`
- `xmin/ymin/xmax/ymax`
- `x_min/y_min/x_max/y_max`
- `left/top/right/bottom`
- Falls back to the first four numeric columns after the image path column.

---

## Running from Source (Linux / macOS / Windows)

```bash
pip install -r requirements.txt
python bbox_editor.py                    # open file dialog on launch
python bbox_editor.py path/to/data.csv  # load directly
```

---

## Building a Windows .exe

Run the following **on a Windows machine** (or in a Windows GitHub Actions runner):

```bat
pip install pyinstaller pyqt6 polars pillow
pyinstaller bbox_editor.spec
```

The output will be at `dist\bbox_editor.exe` — a single self-contained file, no Python install required on the target machine.

### GitHub Actions (cross-compile from Linux)

Add a workflow that runs on `windows-latest`:

```yaml
jobs:
  build-windows:
    runs-on: windows-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.11" }
      - run: pip install pyinstaller pyqt6 polars pillow
      - run: pyinstaller bbox_editor.spec
      - uses: actions/upload-artifact@v4
        with:
          name: bbox_editor_windows
          path: dist/bbox_editor.exe
```

---

## Keyboard Shortcuts

| Key | Action |
|-----|--------|
| `Ctrl+O` | Open CSV |
| `Ctrl+S` | Save CSV (timestamped) |
| `←` / `→` | Previous / Next image |
| Double-click box | Toggle good / bad |

---

## Notes

- Images are displayed fit-to-window; bounding box coordinates are always stored in **original pixel space**.
- Saving appends a timestamp (`data_20240315_143022.csv`) — the original file is never modified.
- Polars is used for all CSV I/O; no pandas dependency.
