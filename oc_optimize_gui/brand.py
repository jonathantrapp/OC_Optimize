"""Brand mark and application icon (DESIGN.md 2.1).

The mark is the thing the product tunes: a GPU voltage/frequency curve drawn
as the driver stores it (stepped), rising to a flat cap. It is painted with
QPainter at every size, so it stays sharp at any DPI and needs no image
assets. The trace uses the clock-trace colour, which ties the icon to every
chart in the app.
"""

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap

from . import theme

NAME = "OC Optimize"
ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)

# Normalised V/F trace: stepped rise (driver bins) then the flat cap.
_TRACE = ((0.00, 0.86), (0.16, 0.86), (0.16, 0.72), (0.30, 0.72), (0.30, 0.56), (0.44, 0.56), (0.44, 0.42),
          (0.58, 0.42), (0.58, 0.30), (1.00, 0.30))
_TRACE_SMALL = ((0.00, 0.84), (0.25, 0.84), (0.25, 0.62), (0.50, 0.62), (0.50, 0.34), (1.00, 0.34))

PLATE = "#1C2023"
PLATE_EDGE = "#3A4146"
TRACE = "#E8C547"
CAP = "#F2F4F3"


def paint_mark(painter, rect, *, plate=True, small=None):
    """Paint the mark into ``rect`` (QRectF). ``plate`` draws the graphite
    tile used for the app icon; without it only the trace and cap tick are
    drawn (for the nav rail, on the window background)."""
    size = min(rect.width(), rect.height())
    small = size < 28 if small is None else small
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    box = QRectF(rect.x() + (rect.width() - size) / 2, rect.y() + (rect.height() - size) / 2, size, size)
    if plate:
        radius = max(1.5, size * 0.14)
        painter.setPen(QPen(QColor(PLATE_EDGE), max(1.0, size / 64)))
        painter.setBrush(QColor(PLATE))
        inset = painter.pen().widthF() / 2
        painter.drawRoundedRect(box.adjusted(inset, inset, -inset, -inset), radius, radius)
        if not small:
            # Faint graticule: the plot the trace lives on.
            grid = QPen(QColor(PLATE_EDGE), max(1.0, size / 128))
            painter.setPen(grid)
            for f in (0.25, 0.5, 0.75):
                x = box.x() + box.width() * f
                y = box.y() + box.height() * f
                painter.drawLine(QPointF(x, box.y() + size * 0.14), QPointF(x, box.bottom() - size * 0.14))
                painter.drawLine(QPointF(box.x() + size * 0.14, y), QPointF(box.right() - size * 0.14, y))
        pad = size * (0.16 if small else 0.17)
    else:
        pad = size * 0.06
    area = box.adjusted(pad, pad, -pad, -pad)
    points = _TRACE_SMALL if small else _TRACE
    path = QPainterPath()
    for i, (fx, fy) in enumerate(points):
        p = QPointF(area.x() + fx * area.width(), area.y() + fy * area.height())
        path.moveTo(p) if i == 0 else path.lineTo(p)
    pen = QPen(QColor(TRACE), max(1.5, size * (0.11 if small else 0.075)))
    pen.setCapStyle(Qt.PenCapStyle.FlatCap)
    pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)
    # The cap: where optimisation stops raising voltage.
    knee_x = area.x() + (0.50 if small else 0.58) * area.width()
    knee_y = area.y() + (0.34 if small else 0.30) * area.height()
    tick = QPen(QColor(CAP if plate else theme.current().text), max(1.0, size * (0.07 if small else 0.045)))
    tick.setCapStyle(Qt.PenCapStyle.FlatCap)
    painter.setPen(tick)
    h = area.height() * (0.20 if small else 0.16)
    painter.drawLine(QPointF(knee_x, knee_y - h), QPointF(knee_x, knee_y + h))
    painter.restore()


def pixmap(size, dpr=1.0, plate=True):
    image = QImage(int(size * dpr), int(size * dpr), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    paint_mark(painter, QRectF(0, 0, size * dpr, size * dpr), plate=plate, small=size < 28)
    painter.end()
    pm = QPixmap.fromImage(image)
    pm.setDevicePixelRatio(dpr)
    return pm


def app_icon():
    icon = QIcon()
    for size in ICON_SIZES:
        icon.addPixmap(pixmap(size))
    return icon


ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)


def ico_bytes(sizes=ICO_SIZES):
    """Multi-resolution Windows .ico: one image per size, each drawn at that
    exact pixel size (small sizes use the simplified mark), stored as
    PNG-compressed entries (supported by Windows since Vista)."""
    import struct
    from PySide6.QtCore import QBuffer, QIODevice

    images = []
    for size in sizes:
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        pixmap(size).toImage().save(buf, "PNG")
        images.append((size, bytes(buf.data())))
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries, blobs = b"", b""
    for size, data in images:
        dim = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset + len(blobs))
        blobs += data
    return header + entries + blobs


def write_icon_files(folder):
    """PNG set plus a multi-resolution .ico for packaging (PyInstaller --icon)."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for size in (16, 32, 48, 256):
        pixmap(size).save(str(folder / f"oc-optimize-{size}.png"))
    ico = folder / "oc-optimize.ico"
    ico.write_bytes(ico_bytes())
    return ico


def mark_size_hint(height):
    return QSize(height, height)
