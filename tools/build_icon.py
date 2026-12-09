"""Prepare the Long Core Control icon (PNG, Windows ICO, macOS ICNS) from the artwork.

The rendered artwork is a rounded tile on a black square. The square is cut away
with an anti-aliased rounded mask so the icon has transparent rounded corners on
the taskbar, the title bar and the sidebar. Uses Qt only (PySide6 is already a
dependency), so no image library is needed.
"""

from __future__ import annotations

import os
import struct
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPainterPath

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "long_core_gui" / "ui" / "assets"
SOURCE_PATH = ASSETS / "long-core-control-source.png"
PNG_PATH = ASSETS / "long-core-control.png"
ICO_PATH = ASSETS / "long-core-control.ico"
ICNS_PATH = ASSETS / "LongCoreControl.icns"
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
ICNS_TYPES = ((b"icp4", 16), (b"icp5", 32), (b"icp6", 64), (b"ic07", 128), (b"ic08", 256), (b"ic09", 512), (b"ic10", 1024))
MARGIN = 0.02  # transparent border kept around the tile, as a fraction of the size
BACKGROUND_LEVEL = 24  # channels below this count as the black surround


def _tile(source: QImage) -> tuple[QRectF, float]:
    """Find the rounded tile's edges and corner radius in the artwork."""
    w, h = source.width(), source.height()

    def background(x: int, y: int) -> bool:
        c = QColor(source.pixel(x, y))
        return max(c.red(), c.green(), c.blue()) < BACKGROUND_LEVEL

    left = next(x for x in range(w) if not background(x, h // 2))
    right = next(x for x in range(w - 1, -1, -1) if not background(x, h // 2))
    top = next(y for y in range(h) if not background(w // 2, y))
    bottom = next(y for y in range(h - 1, -1, -1) if not background(w // 2, y))
    # Along the corner diagonal the arc sits r(1 - 1/sqrt 2) in from the edges.
    diagonal = next(i for i in range(min(w, h)) if not background(left + i, top + i))
    radius = diagonal / (1 - 2 ** -0.5)
    return QRectF(left, top, right - left + 1, bottom - top + 1), radius


def rounded_icon(source: QImage, size: int = 1024) -> QImage:
    tile, radius = _tile(source)
    margin = source.width() * MARGIN
    crop = tile.adjusted(-margin, -margin, margin, margin)
    scale = size / crop.width()
    target = QRectF((tile.left() - crop.left()) * scale, (tile.top() - crop.top()) * scale,
                    tile.width() * scale, tile.height() * scale)
    target = target.adjusted(1.5, 1.5, -1.5, -1.5)  # leave no dark fringe from the old surround
    out = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    path = QPainterPath()
    path.addRoundedRect(target, radius * scale, radius * scale)
    painter.setClipPath(path)
    painter.drawImage(QRectF(0, 0, size, size), source, crop)
    painter.end()
    return out.convertToFormat(QImage.Format.Format_ARGB32)


def _png(image: QImage, size: int) -> bytes:
    scaled = image.scaled(size, size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    scaled.save(buffer, "PNG")
    buffer.close()
    return bytes(data)


def write_ico(image: QImage, path: Path) -> None:
    blobs = [_png(image, size) for size in ICO_SIZES]
    offset = 6 + 16 * len(blobs)
    entries = b""
    for size, blob in zip(ICO_SIZES, blobs):
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(blob), offset)
        offset += len(blob)
    path.write_bytes(struct.pack("<HHH", 0, 1, len(blobs)) + entries + b"".join(blobs))


def write_icns(image: QImage, path: Path) -> None:
    chunks = b""
    for kind, size in ICNS_TYPES:
        blob = _png(image, size)
        chunks += kind + struct.pack(">I", 8 + len(blob)) + blob
    path.write_bytes(b"icns" + struct.pack(">I", 8 + len(chunks)) + chunks)


def main() -> None:
    if not SOURCE_PATH.is_file():
        raise RuntimeError(f"missing source artwork: {SOURCE_PATH}")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")  # build machines may have no display
    app = QGuiApplication.instance() or QGuiApplication([])
    source = QImage(str(SOURCE_PATH)).convertToFormat(QImage.Format.Format_ARGB32)
    if source.width() != source.height():
        raise RuntimeError("icon source artwork must be square")
    icon = rounded_icon(source)
    icon.save(str(PNG_PATH), "PNG")
    write_ico(icon, ICO_PATH)
    write_icns(icon, ICNS_PATH)
    for path in (PNG_PATH, ICO_PATH, ICNS_PATH):
        print(f"Prepared {path.relative_to(ROOT)}")
    del app


if __name__ == "__main__":
    main()
