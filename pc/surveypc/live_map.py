"""Interactive live GNSS map widget for the ENG401 monitoring dashboard.

Renders Web Mercator slippy-map tiles (OpenStreetMap or Esri World Imagery)
fetched asynchronously with a local disk cache, falling back seamlessly to a
lat/lon coordinate grid when offline. Overlays the walked route, current device
position, and permanent clickable observation pins (P1, P2, P3, ...).
"""

from __future__ import annotations

import math
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from .dashboard_model import MarkedPoint

TILE_SIZE = 256
MIN_ZOOM = 3
MAX_ZOOM = 19
DEFAULT_LAT = 39.8902  # Ankara / Hacettepe default before first GNSS fix
DEFAULT_LON = 32.7815
DEFAULT_ZOOM = 17
MAX_LAT = 85.05112878

TILE_PROVIDERS: dict[str, tuple[str, str | None, str]] = {
    "osm": (
        "Harita (OSM)",
        "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
        "© OpenStreetMap",
    ),
    "sat": (
        "Uydu (Esri)",
        "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
        "© Esri, Maxar",
    ),
    "grid": (
        "Izgara (Çevrimdışı)",
        None,
        "Çevrimdışı ızgara",
    ),
}


# ------------------------------------------------------------ Web Mercator math


def latlon_to_world_px(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    """Convert WGS84 (lat, lon) to Web Mercator global pixel coordinates at `zoom`."""
    lat_c = max(-MAX_LAT, min(MAX_LAT, lat))
    scale = TILE_SIZE * (1 << zoom)
    x = (lon + 180.0) / 360.0 * scale
    sin_lat = math.sin(math.radians(lat_c))
    y = (0.5 - math.log((1.0 + sin_lat) / (1.0 - sin_lat)) / (4.0 * math.pi)) * scale
    return x, y


def world_px_to_latlon(wx: float, wy: float, zoom: int) -> tuple[float, float]:
    """Inverse of latlon_to_world_px."""
    scale = TILE_SIZE * (1 << zoom)
    lon = (wx / scale) * 360.0 - 180.0
    n = math.pi - 2.0 * math.pi * (wy / scale)
    lat = math.degrees(math.atan(math.sinh(n)))
    return max(-MAX_LAT, min(MAX_LAT, lat)), max(-180.0, min(180.0, lon))


def meters_per_pixel(lat: float, zoom: int) -> float:
    """Approximate ground resolution (m/px) at `lat` and Web Mercator `zoom`."""
    return 156543.03392 * math.cos(math.radians(lat)) / (1 << zoom)


def nice_scale_bar(lat: float, zoom: int, max_px: int = 120) -> tuple[int, str]:
    """Pick a clean metric scale bar length (pixels, label)."""
    mpp = max(meters_per_pixel(lat, zoom), 1e-6)
    max_m = max_px * mpp
    candidates = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000]
    chosen = candidates[0]
    for c in candidates:
        if c <= max_m:
            chosen = c
        else:
            break
    px = max(24, int(round(chosen / mpp)))
    label = f"{chosen // 1000} km" if chosen >= 1000 else f"{chosen} m"
    return px, label


# ------------------------------------------------------------ Async tile cache


class TileCache(QtCore.QObject):
    """Background HTTP tile fetcher with disk and in-memory LRU caching."""

    tile_ready = QtCore.Signal()

    def __init__(self, cache_dir: Path | None = None, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self.cache_dir = cache_dir or (Path(tempfile.gettempdir()) / "eng401_map_tiles")
        self._pixmaps: OrderedDict[tuple[str, int, int, int], QtGui.QPixmap] = OrderedDict()
        self._raw_ready: dict[tuple[str, int, int, int], bytes] = {}
        self._inflight: set[tuple[str, int, int, int]] = set()
        self._failed_at: dict[tuple[str, int, int, int], float] = {}
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="map-tile")
        self._max_mem = 256
        self._retry_s = 30.0
        self._closed = False

    def shutdown(self) -> None:
        self._closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)

    def get_cached_only(self, provider: str, z: int, x: int, y: int) -> QtGui.QPixmap | None:
        """Return an already-cached tile without scheduling a network fetch (used for zoom fallback)."""
        key = (provider, z, x, y)
        pm = self._pixmaps.get(key)
        if pm is not None:
            return pm
        tile_path = self.cache_dir / provider / str(z) / str(x) / f"{y}.png"
        if tile_path.is_file():
            pm = QtGui.QPixmap(str(tile_path))
            if not pm.isNull():
                self._store_pixmap(key, pm)
                return pm
        return None

    def get_pixmap(self, provider: str, z: int, x: int, y: int) -> QtGui.QPixmap | None:
        """Return cached QPixmap immediately if available, else schedule async fetch."""
        url_tpl = TILE_PROVIDERS.get(provider, ("", None, ""))[1]
        if url_tpl is None:
            return None
        key = (provider, z, x, y)

        # Promote downloaded raw bytes to QPixmap on the GUI thread.
        with self._lock:
            raw = self._raw_ready.pop(key, None)
        if raw is not None:
            pm = QtGui.QPixmap()
            if pm.loadFromData(raw):
                self._store_pixmap(key, pm)
                return pm

        pm = self._pixmaps.get(key)
        if pm is not None:
            self._pixmaps.move_to_end(key)
            return pm

        # Check disk cache synchronously (fast local read).
        tile_path = self.cache_dir / provider / str(z) / str(x) / f"{y}.png"
        if tile_path.is_file():
            pm = QtGui.QPixmap(str(tile_path))
            if not pm.isNull():
                self._store_pixmap(key, pm)
                return pm

        # Schedule background download if not already in flight or recently failed.
        now = time.monotonic()
        with self._lock:
            if self._closed or key in self._inflight:
                return None
            failed = self._failed_at.get(key)
            if failed is not None and (now - failed) < self._retry_s:
                return None
            self._inflight.add(key)

        url = url_tpl.format(z=z, x=x, y=y)
        self._pool.submit(self._fetch, key, url, tile_path)
        return None

    def _store_pixmap(self, key: tuple[str, int, int, int], pm: QtGui.QPixmap) -> None:
        self._pixmaps[key] = pm
        self._pixmaps.move_to_end(key)
        while len(self._pixmaps) > self._max_mem:
            self._pixmaps.popitem(last=False)

    def _fetch(self, key: tuple[str, int, int, int], url: str, tile_path: Path) -> None:
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "ENG401-SurveyDashboard/1.0 (+https://openstreetmap.org)"},
            )
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                data = resp.read()
            if not data:
                raise OSError("empty tile")
            try:
                tile_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = tile_path.with_suffix(".tmp")
                tmp.write_bytes(data)
                tmp.replace(tile_path)
            except OSError:
                pass
            with self._lock:
                self._raw_ready[key] = data
                self._failed_at.pop(key, None)
                self._inflight.discard(key)
            if not self._closed:
                self.tile_ready.emit()
        except (urllib.error.URLError, OSError, TimeoutError):
            with self._lock:
                self._failed_at[key] = time.monotonic()
                self._inflight.discard(key)


# ------------------------------------------------------------ Popup info card


class MarkerPopupCard(QtWidgets.QFrame):
    """Floating card displayed on the map when an observation pin (P1, P2, ...) is clicked."""

    closed = QtCore.Signal()

    def __init__(self, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("markerPopup")
        self.setStyleSheet(
            """
            QFrame#markerPopup {
                background-color: rgba(255, 255, 255, 246);
                border: 1.5px solid #15803d;
                border-radius: 8px;
            }
            QLabel#popupTitle {
                color: #ffffff;
                background-color: #15803d;
                font-weight: 700;
                font-size: 13px;
                padding: 5px 10px;
                border-top-left-radius: 6px;
                border-top-right-radius: 6px;
            }
            QPushButton#popupClose {
                color: #ffffff;
                background-color: transparent;
                border: none;
                font-weight: 700;
                font-size: 14px;
                padding: 2px 8px;
            }
            QPushButton#popupClose:hover {
                background-color: rgba(255, 255, 255, 45);
                border-radius: 4px;
            }
            """
        )
        shadow = QtWidgets.QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(16)
        shadow.setOffset(0, 3)
        shadow.setColor(QtGui.QColor(0, 0, 0, 75))
        self.setGraphicsEffect(shadow)

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 8)
        outer.setSpacing(6)

        header = QtWidgets.QWidget()
        header.setFixedHeight(32)
        header.setStyleSheet("background-color: #15803d; border-top-left-radius: 6px; border-top-right-radius: 6px;")
        hl = QtWidgets.QHBoxLayout(header)
        hl.setContentsMargins(10, 0, 4, 0)
        self.title_lbl = QtWidgets.QLabel("P1 — Gözlem Noktası")
        self.title_lbl.setStyleSheet("color: #ffffff; font-weight: 700; font-size: 13px;")
        close_btn = QtWidgets.QPushButton("✕")
        close_btn.setObjectName("popupClose")
        close_btn.setCursor(QtCore.Qt.PointingHandCursor)
        close_btn.clicked.connect(self._on_close)
        hl.addWidget(self.title_lbl, 1)
        hl.addWidget(close_btn, 0)
        outer.addWidget(header, 0)

        body = QtWidgets.QWidget()
        self.form = QtWidgets.QFormLayout(body)
        self.form.setContentsMargins(10, 2, 10, 2)
        self.form.setHorizontalSpacing(10)
        self.form.setVerticalSpacing(3)
        self.form.setLabelAlignment(QtCore.Qt.AlignRight)
        outer.addWidget(body, 0)

        self.setFixedWidth(365)
        self.hide()

    def _on_close(self) -> None:
        self.hide()
        self.closed.emit()

    def show_point(self, pt: MarkedPoint) -> None:
        self.title_lbl.setText(f"{pt.label}  —  Gözlem Noktası")
        while self.form.rowCount():
            self.form.removeRow(0)
        for caption, value in pt.detail_rows():
            k_lbl = QtWidgets.QLabel(f"{caption}:")
            k_lbl.setStyleSheet("color: #4b5563; font-size: 11.5px; font-weight: 600;")
            v_lbl = QtWidgets.QLabel(value)
            v_lbl.setStyleSheet("color: #111827; font-size: 11.5px;")
            v_lbl.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
            v_lbl.setWordWrap(True)
            self.form.addRow(k_lbl, v_lbl)
        self.adjustSize()
        self.show()
        self.raise_()


# ------------------------------------------------------------ Interactive Map Canvas


class LiveMapCanvas(QtWidgets.QWidget):
    """Pannable, zoomable slippy map canvas with live track, position and clickable P-pins."""

    auto_follow_changed = QtCore.Signal(bool)
    point_selected = QtCore.Signal(object)  # MarkedPoint | None

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(400, 320)
        self.setMouseTracking(True)

        self.center_lat = DEFAULT_LAT
        self.center_lon = DEFAULT_LON
        self.zoom = DEFAULT_ZOOM
        self.provider = "osm"
        self.auto_follow = True

        self.track: list[tuple[float, float]] = []
        self.points: list[MarkedPoint] = []
        self.last_cog: float | None = None
        self.selected_point_index: int | None = None

        self._pin_hits: list[tuple[MarkedPoint, QtCore.QPointF, QtCore.QRectF]] = []
        self._dragging = False
        self._drag_moved = False
        self._drag_last = QtCore.QPointF()
        self._hover_latlon: tuple[float, float] | None = None
        self._had_first_fix = False

        self.tiles = TileCache(parent=self)
        self.tiles.tile_ready.connect(self.update)

        self.popup = MarkerPopupCard(self)
        self.popup.closed.connect(self._on_popup_closed)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self.tiles.shutdown()
        super().closeEvent(event)

    # ------------------------------------------------------------ public controls

    def set_provider(self, provider: str) -> None:
        if provider in TILE_PROVIDERS:
            self.provider = provider
            self.update()

    def set_auto_follow(self, enabled: bool) -> None:
        self.auto_follow = enabled
        if enabled and self.track:
            self.center_lat, self.center_lon = self.track[-1]
        self.update()

    def zoom_by(self, delta: int, anchor: QtCore.QPointF | None = None) -> None:
        new_z = max(MIN_ZOOM, min(MAX_ZOOM, self.zoom + delta))
        if new_z == self.zoom:
            return
        if anchor is not None:
            lat_a, lon_a = self.screen_to_latlon(anchor.x(), anchor.y())
            self.zoom = new_z
            wx_a, wy_a = latlon_to_world_px(lat_a, lon_a, self.zoom)
            cx = wx_a - (anchor.x() - self.width() / 2.0)
            cy = wy_a - (anchor.y() - self.height() / 2.0)
            self.center_lat, self.center_lon = world_px_to_latlon(cx, cy, self.zoom)
        else:
            self.zoom = new_z
        self._reposition_popup()
        self.update()

    def fit_track(self) -> None:
        coords = list(self.track) + [(p.lat, p.lon) for p in self.points]
        if not coords:
            return
        lats = [c[0] for c in coords]
        lons = [c[1] for c in coords]
        min_lat, max_lat = min(lats), max(lats)
        min_lon, max_lon = min(lons), max(lons)
        self.center_lat = (min_lat + max_lat) / 2.0
        self.center_lon = (min_lon + max_lon) / 2.0

        w = max(120, self.width() - 90)
        h = max(120, self.height() - 90)
        chosen_z = MAX_ZOOM
        for z in range(MAX_ZOOM, MIN_ZOOM - 1, -1):
            x0, y0 = latlon_to_world_px(max_lat, min_lon, z)
            x1, y1 = latlon_to_world_px(min_lat, max_lon, z)
            if abs(x1 - x0) <= w and abs(y1 - y0) <= h:
                chosen_z = z
                break
        self.zoom = min(chosen_z, 18) if len(coords) > 1 else 17
        self.auto_follow = False
        self.auto_follow_changed.emit(False)
        self._reposition_popup()
        self.update()

    def update_state(
        self,
        track: list[tuple[float, float]],
        points: list[MarkedPoint],
        last_cog: float | None = None,
    ) -> None:
        self.track = list(track)
        self.points = list(points)
        self.last_cog = last_cog
        if self.track:
            if not self._had_first_fix:
                self._had_first_fix = True
                self.center_lat, self.center_lon = self.track[-1]
                self.zoom = 17
            elif self.auto_follow:
                self.center_lat, self.center_lon = self.track[-1]
        self._reposition_popup()
        self.update()

    def select_point(self, index: int | None, center: bool = False) -> None:
        if index is None:
            self.selected_point_index = None
            self.popup.hide()
            self.point_selected.emit(None)
            self.update()
            return
        pt = next((p for p in self.points if p.index == index), None)
        if pt is None:
            return
        self.selected_point_index = pt.index
        if center:
            self.auto_follow = False
            self.auto_follow_changed.emit(False)
            self.center_lat, self.center_lon = pt.lat, pt.lon
        self.popup.show_point(pt)
        self._reposition_popup()
        self.point_selected.emit(pt)
        self.update()

    def _on_popup_closed(self) -> None:
        self.selected_point_index = None
        self.point_selected.emit(None)
        self.update()

    # ------------------------------------------------------------ coordinate helpers

    def latlon_to_screen(self, lat: float, lon: float) -> QtCore.QPointF:
        cx, cy = latlon_to_world_px(self.center_lat, self.center_lon, self.zoom)
        wx, wy = latlon_to_world_px(lat, lon, self.zoom)
        return QtCore.QPointF(self.width() / 2.0 + (wx - cx), self.height() / 2.0 + (wy - cy))

    def screen_to_latlon(self, sx: float, sy: float) -> tuple[float, float]:
        cx, cy = latlon_to_world_px(self.center_lat, self.center_lon, self.zoom)
        wx = cx + (sx - self.width() / 2.0)
        wy = cy + (sy - self.height() / 2.0)
        return world_px_to_latlon(wx, wy, self.zoom)

    def _hit_test_pin(self, pos: QtCore.QPointF) -> MarkedPoint | None:
        for pt, anchor, rect in reversed(self._pin_hits):
            if rect.contains(pos):
                return pt
            dx = pos.x() - anchor.x()
            dy = pos.y() - anchor.y()
            if dx * dx + dy * dy <= 16.0 * 16.0:
                return pt
        return None

    def _reposition_popup(self) -> None:
        if self.selected_point_index is None or not self.popup.isVisible():
            return
        pt = next((p for p in self.points if p.index == self.selected_point_index), None)
        if pt is None:
            self.popup.hide()
            return
        pos = self.latlon_to_screen(pt.lat, pt.lon)
        pw, ph = self.popup.width(), self.popup.height()
        margin = 10
        # Place above the pin when there is room, else below; clamp inside viewport.
        x = int(pos.x() - pw / 2.0)
        x = max(margin, min(self.width() - pw - margin, x))
        y_above = int(pos.y() - ph - 36)
        y_below = int(pos.y() + 18)
        if y_above >= margin:
            y = y_above
        elif y_below + ph <= self.height() - margin:
            y = y_below
        else:
            y = max(margin, min(self.height() - ph - margin, int(pos.y() - ph / 2)))
        self.popup.move(x, y)

    # ------------------------------------------------------------ mouse events

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._reposition_popup()

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        delta = 1 if event.angleDelta().y() > 0 else -1
        self.zoom_by(delta, event.position())
        event.accept()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.LeftButton:
            self._dragging = True
            self._drag_moved = False
            self._drag_last = event.position()
            event.accept()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        pos = event.position()
        self._hover_latlon = self.screen_to_latlon(pos.x(), pos.y())
        if self._dragging:
            dx = pos.x() - self._drag_last.x()
            dy = pos.y() - self._drag_last.y()
            if abs(dx) > 2 or abs(dy) > 2:
                self._drag_moved = True
                if self.auto_follow:
                    self.auto_follow = False
                    self.auto_follow_changed.emit(False)
                cx, cy = latlon_to_world_px(self.center_lat, self.center_lon, self.zoom)
                self.center_lat, self.center_lon = world_px_to_latlon(cx - dx, cy - dy, self.zoom)
                self._drag_last = pos
                self._reposition_popup()
                self.update()
            return

        hit = self._hit_test_pin(pos)
        self.setCursor(QtCore.Qt.PointingHandCursor if hit else QtCore.Qt.OpenHandCursor)
        self.update()

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.LeftButton and self._dragging:
            was_drag = self._drag_moved
            self._dragging = False
            self._drag_moved = False
            if not was_drag:
                hit = self._hit_test_pin(event.position())
                if hit is not None:
                    self.select_point(hit.index, center=False)
                elif self.selected_point_index is not None:
                    self.select_point(None)
            event.accept()

    # ------------------------------------------------------------ painting

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHints(QtGui.QPainter.Antialiasing | QtGui.QPainter.SmoothPixmapTransform)

        w, h = self.width(), self.height()
        painter.fillRect(0, 0, w, h, QtGui.QColor("#eef2f6"))

        any_tile = self._draw_tiles(painter, w, h)
        if self.provider == "grid" or not any_tile:
            self._draw_graticule(painter, w, h)

        self._draw_route(painter)
        self._draw_current_position(painter)
        self._draw_pins(painter)
        self._draw_hud(painter, w, h, any_tile)

    def _draw_tiles(self, painter: QtGui.QPainter, w: int, h: int) -> bool:
        if self.provider == "grid":
            return False
        cx, cy = latlon_to_world_px(self.center_lat, self.center_lon, self.zoom)
        left = cx - w / 2.0
        top = cy - h / 2.0
        n_tiles = 1 << self.zoom
        tx0 = int(math.floor(left / TILE_SIZE))
        tx1 = int(math.floor((left + w) / TILE_SIZE))
        ty0 = max(0, int(math.floor(top / TILE_SIZE)))
        ty1 = min(n_tiles - 1, int(math.floor((top + h) / TILE_SIZE)))

        drawn = False
        for tx in range(tx0, tx1 + 1):
            wx_tile = tx % n_tiles
            sx = int(round(tx * TILE_SIZE - left))
            for ty in range(ty0, ty1 + 1):
                sy = int(round(ty * TILE_SIZE - top))
                pm = self.tiles.get_pixmap(self.provider, self.zoom, wx_tile, ty)
                if pm is not None:
                    painter.drawPixmap(sx, sy, TILE_SIZE, TILE_SIZE, pm)
                    drawn = True
                elif self.zoom > MIN_ZOOM:
                    # Smoothly upscale cached parent tile while higher-zoom tile downloads.
                    parent = self.tiles.get_cached_only(self.provider, self.zoom - 1, wx_tile >> 1, ty >> 1)
                    if parent is not None:
                        sub_x = (wx_tile & 1) * (TILE_SIZE // 2)
                        sub_y = (ty & 1) * (TILE_SIZE // 2)
                        painter.drawPixmap(
                            QtCore.QRect(sx, sy, TILE_SIZE, TILE_SIZE),
                            parent,
                            QtCore.QRect(sub_x, sub_y, TILE_SIZE // 2, TILE_SIZE // 2),
                        )
                        drawn = True
        return drawn

    def _draw_graticule(self, painter: QtGui.QPainter, w: int, h: int) -> None:
        """Draw clean lat/lon grid lines for offline mode or while tiles are loading."""
        lat_top, lon_left = self.screen_to_latlon(0, 0)
        lat_bot, lon_right = self.screen_to_latlon(w, h)
        span_deg = max(abs(lat_top - lat_bot), abs(lon_right - lon_left), 1e-6)
        raw_step = span_deg / 5.0
        mag = 10.0 ** math.floor(math.log10(raw_step))
        step = mag
        for m in (1.0, 2.0, 5.0, 10.0):
            if m * mag >= raw_step:
                step = m * mag
                break

        pen = QtGui.QPen(QtGui.QColor("#cbd5e1"), 1, QtCore.Qt.DashLine)
        painter.setPen(pen)
        font = QtGui.QFont("", 8)
        painter.setFont(font)

        start_lon = math.floor(lon_left / step) * step
        lon = start_lon
        while lon <= lon_right + step:
            p = self.latlon_to_screen(self.center_lat, lon)
            x = int(round(p.x()))
            painter.setPen(pen)
            painter.drawLine(x, 0, x, h)
            painter.setPen(QtGui.QColor("#64748b"))
            painter.drawText(x + 3, 14, f"{lon:.5f}°")
            lon += step

        start_lat = math.floor(lat_bot / step) * step
        lat = start_lat
        while lat <= lat_top + step:
            p = self.latlon_to_screen(lat, self.center_lon)
            y = int(round(p.y()))
            painter.setPen(pen)
            painter.drawLine(0, y, w, y)
            painter.setPen(QtGui.QColor("#64748b"))
            painter.drawText(6, y - 3, f"{lat:.5f}°")
            lat += step

    def _draw_route(self, painter: QtGui.QPainter) -> None:
        if len(self.track) < 2:
            return
        poly = QtGui.QPolygonF([self.latlon_to_screen(lat, lon) for lat, lon in self.track])

        halo = QtGui.QPen(QtGui.QColor(255, 255, 255, 215), 6.0, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin)
        painter.setPen(halo)
        painter.drawPolyline(poly)

        line = QtGui.QPen(QtGui.QColor("#1a73e8"), 3.2, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin)
        painter.setPen(line)
        painter.drawPolyline(poly)

        # Start marker (hollow circle)
        start_pt = poly.at(0)
        painter.setPen(QtGui.QPen(QtGui.QColor("#1a73e8"), 2.2))
        painter.setBrush(QtGui.QColor("#ffffff"))
        painter.drawEllipse(start_pt, 5.0, 5.0)

    def _draw_current_position(self, painter: QtGui.QPainter) -> None:
        if not self.track:
            return
        pos = self.latlon_to_screen(*self.track[-1])

        # Soft halo ring
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(QtGui.QColor(220, 38, 38, 55))
        painter.drawEllipse(pos, 15.0, 15.0)

        # Optional heading triangle
        if self.last_cog is not None:
            rad = math.radians(self.last_cog)
            dx = math.sin(rad)
            dy = -math.cos(rad)
            tip = QtCore.QPointF(pos.x() + dx * 17.0, pos.y() + dy * 17.0)
            left = QtCore.QPointF(pos.x() + dx * 7.0 - dy * 5.0, pos.y() + dy * 7.0 + dx * 5.0)
            right = QtCore.QPointF(pos.x() + dx * 7.0 + dy * 5.0, pos.y() + dy * 7.0 - dx * 5.0)
            painter.setPen(QtGui.QPen(QtGui.QColor("#ffffff"), 1.2))
            painter.setBrush(QtGui.QColor("#dc2626"))
            painter.drawPolygon(QtGui.QPolygonF([tip, left, right]))

        # Inner position dot
        painter.setPen(QtGui.QPen(QtGui.QColor("#ffffff"), 2.5))
        painter.setBrush(QtGui.QColor("#dc2626"))
        painter.drawEllipse(pos, 6.5, 6.5)

    def _draw_pins(self, painter: QtGui.QPainter) -> None:
        self._pin_hits.clear()
        font = QtGui.QFont("", 9, QtGui.QFont.Bold)
        painter.setFont(font)
        fm = QtGui.QFontMetrics(font)

        for pt in self.points:
            anchor = self.latlon_to_screen(pt.lat, pt.lon)
            selected = pt.index == self.selected_point_index

            # Leader line if popup is visible for this pin
            if selected and self.popup.isVisible():
                pr = self.popup.geometry()
                tx = max(pr.left() + 14, min(pr.right() - 14, anchor.x()))
                ty = pr.bottom() if anchor.y() > pr.bottom() else (pr.top() if anchor.y() < pr.top() else anchor.y())
                target = QtCore.QPointF(tx, ty)
                painter.setPen(QtGui.QPen(QtGui.QColor("#d97706"), 1.8, QtCore.Qt.DashLine))
                painter.drawLine(anchor, target)

            label = pt.label
            tw = fm.horizontalAdvance(label)
            badge_w = max(28, tw + 12)
            badge_h = 20
            stem_h = 8

            # Ground shadow ellipse
            painter.setPen(QtCore.Qt.NoPen)
            painter.setBrush(QtGui.QColor(0, 0, 0, 65))
            painter.drawEllipse(QtCore.QPointF(anchor.x(), anchor.y() + 1.5), 6.0, 2.5)

            # Badge rectangle above anchor + triangular pointer down to exact GNSS anchor
            badge_rect = QtCore.QRectF(
                anchor.x() - badge_w / 2.0,
                anchor.y() - stem_h - badge_h,
                badge_w,
                badge_h,
            )
            fill_color = QtGui.QColor("#d97706") if selected else QtGui.QColor("#15803d")
            border_color = QtGui.QColor("#ffffff")

            # Pointer triangle
            tri = QtGui.QPolygonF([
                anchor,
                QtCore.QPointF(anchor.x() - 5.5, badge_rect.bottom() - 1.5),
                QtCore.QPointF(anchor.x() + 5.5, badge_rect.bottom() - 1.5),
            ])
            painter.setPen(QtGui.QPen(border_color, 1.5))
            painter.setBrush(fill_color)
            painter.drawPolygon(tri)

            # Rounded label badge
            painter.setPen(QtGui.QPen(border_color, 2.2 if selected else 1.8))
            painter.setBrush(fill_color)
            painter.drawRoundedRect(badge_rect, 6.0, 6.0)

            # Exact anchor dot
            painter.setPen(QtGui.QPen(border_color, 1.4))
            painter.setBrush(fill_color)
            painter.drawEllipse(anchor, 3.2, 3.2)

            # Pin text (P1, P2, P3, ...)
            painter.setPen(QtGui.QColor("#ffffff"))
            painter.drawText(badge_rect, QtCore.Qt.AlignCenter, label)

            hit_rect = badge_rect.united(QtCore.QRectF(anchor.x() - 8, anchor.y() - 8, 16, 16))
            self._pin_hits.append((pt, anchor, hit_rect))

    def _draw_hud(self, painter: QtGui.QPainter, w: int, h: int, has_tiles: bool) -> None:
        # Banner if waiting for GNSS fix
        if not self.track:
            banner = QtCore.QRectF(w / 2.0 - 115, 12, 230, 28)
            painter.setPen(QtGui.QPen(QtGui.QColor("#cbd5e1"), 1))
            painter.setBrush(QtGui.QColor(255, 255, 255, 230))
            painter.drawRoundedRect(banner, 6, 6)
            painter.setPen(QtGui.QColor("#334155"))
            painter.setFont(QtGui.QFont("", 9, QtGui.QFont.DemiBold))
            painter.drawText(banner, QtCore.Qt.AlignCenter, "GNSS fix bekleniyor…")

        # Scale bar (bottom-left)
        bar_px, bar_lbl = nice_scale_bar(self.center_lat, self.zoom)
        bx, by = 14, h - 18
        bg = QtCore.QRectF(bx - 6, by - 22, bar_px + 12, 28)
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(QtGui.QColor(255, 255, 255, 210))
        painter.drawRoundedRect(bg, 4, 4)
        painter.setPen(QtGui.QPen(QtGui.QColor("#1e293b"), 2.0))
        painter.drawLine(bx, by, bx + bar_px, by)
        painter.drawLine(bx, by - 5, bx, by)
        painter.drawLine(bx + bar_px, by - 5, bx + bar_px, by)
        painter.setFont(QtGui.QFont("", 8.5, QtGui.QFont.DemiBold))
        painter.drawText(QtCore.QRectF(bx, by - 20, bar_px, 16), QtCore.Qt.AlignCenter, bar_lbl)

        # Attribution & status pill (bottom-right)
        attr = TILE_PROVIDERS[self.provider][2]
        if self.provider != "grid" and not has_tiles:
            attr = f"{attr} (harita karoları yükleniyor / çevrimdışı ızgara)"
        coord_txt = ""
        if self._hover_latlon is not None:
            coord_txt = f"{self._hover_latlon[0]:.6f}, {self._hover_latlon[1]:.6f}  |  "
        footer = f"{coord_txt}z{self.zoom}  |  {attr}"
        painter.setFont(QtGui.QFont("", 8))
        fm = QtGui.QFontMetrics(painter.font())
        fw = fm.horizontalAdvance(footer) + 14
        fr = QtCore.QRectF(w - fw - 10, h - 24, fw, 18)
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(QtGui.QColor(255, 255, 255, 210))
        painter.drawRoundedRect(fr, 4, 4)
        painter.setPen(QtGui.QColor("#334155"))
        painter.drawText(fr, QtCore.Qt.AlignCenter, footer)


# ------------------------------------------------------------ Composite Panel


class LiveMapPanel(QtWidgets.QWidget):
    """Toolbar + interactive LiveMapCanvas ready to drop into the Dashboard."""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._last_point_count = 0

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        bar = QtWidgets.QHBoxLayout()
        bar.setSpacing(6)

        self.basemap = QtWidgets.QComboBox()
        for key, (label, _, _) in TILE_PROVIDERS.items():
            self.basemap.addItem(label, key)
        self.basemap.currentIndexChanged.connect(self._on_basemap)

        self.btn_zoom_out = QtWidgets.QToolButton()
        self.btn_zoom_out.setText("−")
        self.btn_zoom_out.setToolTip("Uzaklaştır")
        self.btn_zoom_in = QtWidgets.QToolButton()
        self.btn_zoom_in.setText("+")
        self.btn_zoom_in.setToolTip("Yakınlaştır")

        self.btn_follow = QtWidgets.QPushButton("Takip Et")
        self.btn_follow.setCheckable(True)
        self.btn_follow.setChecked(True)
        self.btn_follow.setToolTip("Haritayı cihazın güncel konumuna odaklı tut")

        self.btn_fit = QtWidgets.QPushButton("Rotaya Sığdır")
        self.btn_fit.setToolTip("Tüm rotayı ve işaretli noktaları ekrana sığdır")

        self.point_picker = QtWidgets.QComboBox()
        self.point_picker.setMinimumWidth(140)
        self.point_picker.addItem("Noktalar (0)", None)
        self.point_picker.activated.connect(self._on_pick_point)

        bar.addWidget(QtWidgets.QLabel("Altlık:"))
        bar.addWidget(self.basemap)
        bar.addWidget(self.btn_zoom_out)
        bar.addWidget(self.btn_zoom_in)
        bar.addWidget(self.btn_follow)
        bar.addWidget(self.btn_fit)
        bar.addStretch(1)
        bar.addWidget(self.point_picker)
        layout.addLayout(bar)

        self.canvas = LiveMapCanvas(self)
        layout.addWidget(self.canvas, 1)

        self.btn_zoom_in.clicked.connect(lambda: self.canvas.zoom_by(1))
        self.btn_zoom_out.clicked.connect(lambda: self.canvas.zoom_by(-1))
        self.btn_follow.toggled.connect(self.canvas.set_auto_follow)
        self.btn_fit.clicked.connect(self.canvas.fit_track)
        self.canvas.auto_follow_changed.connect(self._sync_follow_btn)
        self.canvas.point_selected.connect(self._sync_picker)

    def _on_basemap(self, idx: int) -> None:
        key = self.basemap.itemData(idx)
        if key:
            self.canvas.set_provider(key)

    def _sync_follow_btn(self, enabled: bool) -> None:
        self.btn_follow.blockSignals(True)
        self.btn_follow.setChecked(enabled)
        self.btn_follow.blockSignals(False)

    def _on_pick_point(self, idx: int) -> None:
        pt_idx = self.point_picker.itemData(idx)
        if pt_idx is None:
            self.canvas.select_point(None)
        else:
            self.canvas.select_point(int(pt_idx), center=True)

    def _sync_picker(self, pt: MarkedPoint | None) -> None:
        self.point_picker.blockSignals(True)
        if pt is None:
            self.point_picker.setCurrentIndex(0)
        else:
            for i in range(self.point_picker.count()):
                if self.point_picker.itemData(i) == pt.index:
                    self.point_picker.setCurrentIndex(i)
                    break
        self.point_picker.blockSignals(False)

    def update_state(
        self,
        track_latlon: list[tuple[float, float]],
        marked_points: list[MarkedPoint],
        last_cog: float | None = None,
    ) -> None:
        self.canvas.update_state(track_latlon, marked_points, last_cog=last_cog)
        if len(marked_points) != self._last_point_count:
            self._last_point_count = len(marked_points)
            cur_data = self.point_picker.currentData()
            self.point_picker.blockSignals(True)
            self.point_picker.clear()
            self.point_picker.addItem(f"Noktalar ({len(marked_points)})", None)
            for pt in marked_points:
                t_short = pt.utc[11:19] + "Z" if pt.utc and len(pt.utc) >= 19 else f"t+{pt.t_s:.0f}s"
                self.point_picker.addItem(f"{pt.label} ({t_short})", pt.index)
            if cur_data is not None:
                for i in range(self.point_picker.count()):
                    if self.point_picker.itemData(i) == cur_data:
                        self.point_picker.setCurrentIndex(i)
                        break
            self.point_picker.blockSignals(False)
