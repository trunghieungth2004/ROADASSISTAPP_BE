import math
import sys
import threading
from collections import OrderedDict
from io import BytesIO
from pathlib import Path

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.screen import ModalScreen
from textual.widgets import Static

for parent in Path(__file__).resolve().parents:
    if (parent / "tui_common").is_dir():
        if str(parent) not in sys.path:
            sys.path.insert(0, str(parent))
        break

from .status import read_tiles

try:
    from PIL import Image, ImageDraw
except Exception:
    Image = None
    ImageDraw = None

DEFAULT_LAT = 10.7769
DEFAULT_LNG = 106.7009
DEFAULT_MIN_ZOOM = 14
DEFAULT_MAX_ZOOM = 17
TILE_PIXELS = 256


def size_text(value) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "-"
    amount = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if amount < 1024.0 or unit == "TiB":
            if unit == "B":
                return f"{int(amount):,} B"
            return f"{amount:.1f} {unit}"
        amount /= 1024.0
    return f"{amount:.1f} TiB"


def clamp(value, low, high):
    return max(low, min(high, value))


def lat_lng_to_tile_float(lat, lng, zoom):
    z = int(clamp(int(zoom), 0, 22))
    lat = clamp(float(lat), -85.05112878, 85.05112878)
    lng = clamp(float(lng), -180.0, 180.0)
    n = float(1 << z)
    x = (lng + 180.0) / 360.0 * n
    lat_rad = math.radians(lat)
    y = (
        1.0 - math.asinh(math.tan(lat_rad)) / math.pi
    ) / 2.0 * n
    return x, y


def lat_lng_to_tile(lat, lng, zoom):
    x, y = lat_lng_to_tile_float(lat, lng, zoom)
    n = 1 << int(zoom)
    return clamp(int(x), 0, n - 1), clamp(int(y), 0, n - 1)


def tile_float_to_lat_lng(x, y, zoom):
    n = float(1 << int(zoom))
    lng = float(x) / n * 360.0 - 180.0
    lat = math.degrees(
        math.atan(
            math.sinh(math.pi * (1.0 - 2.0 * float(y) / n))
        )
    )
    return lat, lng


def tile_to_lat_lng(x, y, zoom):
    return tile_float_to_lat_lng(float(x) + 0.5, float(y) + 0.5, zoom)


def preview_defaults(payload):
    payload = payload if isinstance(payload, dict) else {}
    manifest = payload.get("manifest") if isinstance(payload.get("manifest"), dict) else {}
    lat = DEFAULT_LAT
    lng = DEFAULT_LNG
    zoom = manifest.get("zoom") if isinstance(manifest.get("zoom"), dict) else {}
    try:
        min_zoom = int(zoom.get("min", DEFAULT_MIN_ZOOM))
        max_zoom = int(zoom.get("max", DEFAULT_MAX_ZOOM))
    except (TypeError, ValueError):
        min_zoom, max_zoom = DEFAULT_MIN_ZOOM, DEFAULT_MAX_ZOOM
    min_zoom = clamp(min_zoom, 0, 22)
    max_zoom = clamp(max_zoom, min_zoom, 22)
    start_zoom = clamp(16, min_zoom, max_zoom)
    return lat, lng, start_zoom, min_zoom, max_zoom


def decode_tile(data):
    if Image is None:
        return None, "Pillow is not installed"
    try:
        with Image.open(BytesIO(data)) as opened:
            image = opened.convert("RGB")
        image.load()
    except Exception as error:
        return None, f"invalid image: {error}"
    return image, None


def tile_columns_for(columns):
    raw = int(columns) // 4
    raw = max(16, min(32, raw))
    if raw % 2:
        raw -= 1
    return max(16, raw)


def viewport_geometry(center_x, center_y, zoom, columns, rows):
    columns = max(8, int(columns))
    rows = max(4, int(rows))
    z = int(zoom)
    tile_cols = tile_columns_for(columns)
    scale = TILE_PIXELS / float(tile_cols)
    view_width = columns * scale
    view_height = rows * 2 * scale
    center_px_x = float(center_x) * TILE_PIXELS
    center_px_y = float(center_y) * TILE_PIXELS
    left = center_px_x - view_width / 2.0
    top = center_px_y - view_height / 2.0
    right = left + view_width
    bottom = top + view_height
    min_tx = int(math.floor(left / TILE_PIXELS))
    max_tx = int(math.ceil(right / TILE_PIXELS)) - 1
    min_ty = int(math.floor(top / TILE_PIXELS))
    max_ty = int(math.ceil(bottom / TILE_PIXELS)) - 1
    if max_tx < min_tx:
        max_tx = min_tx
    if max_ty < min_ty:
        max_ty = min_ty
    canvas_width = (max_tx - min_tx + 1) * TILE_PIXELS
    canvas_height = (max_ty - min_ty + 1) * TILE_PIXELS
    box_x0 = clamp(left - min_tx * TILE_PIXELS, 0.0, float(canvas_width))
    box_x1 = clamp(right - min_tx * TILE_PIXELS, 0.0, float(canvas_width))
    box_y0 = clamp(top - min_ty * TILE_PIXELS, 0.0, float(canvas_height))
    box_y1 = clamp(bottom - min_ty * TILE_PIXELS, 0.0, float(canvas_height))
    if box_x1 <= box_x0 + 1.0:
        box_x1 = min(float(canvas_width), box_x0 + 1.0)
    if box_y1 <= box_y0 + 1.0:
        box_y1 = min(float(canvas_height), box_y0 + 1.0)
    world = 1 << z
    tiles = []
    valid = []
    outside = 0
    for tile_y in range(min_ty, max_ty + 1):
        for tile_x in range(min_tx, max_tx + 1):
            tiles.append((tile_x, tile_y))
            if 0 <= tile_x < world and 0 <= tile_y < world:
                valid.append((tile_x, tile_y))
            else:
                outside += 1
    return {
        "zoom": z,
        "columns": columns,
        "rows": rows,
        "tile_cols": tile_cols,
        "view_width": view_width,
        "view_height": view_height,
        "left": left,
        "top": top,
        "right": right,
        "bottom": bottom,
        "min_tx": min_tx,
        "max_tx": max_tx,
        "min_ty": min_ty,
        "max_ty": max_ty,
        "canvas_size": (canvas_width, canvas_height),
        "output_size": (columns, rows * 2),
        "box": (box_x0, box_y0, box_x1, box_y1),
        "tiles": tiles,
        "valid": valid,
        "outside": outside,
    }


def _resample():
    return getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)


def render_canvas_text(image, columns, rows):
    if Image is None:
        return None, "Pillow is not installed"
    columns = max(1, int(columns))
    rows = max(1, int(rows))
    target = (columns, rows * 2)
    try:
        resized = image.convert("RGB")
        if resized.size != target:
            resized = resized.resize(target, _resample())
    except Exception as error:
        return None, f"render failed: {error}"
    pixels = resized.load()
    text = Text()
    for row in range(rows):
        y = row * 2
        for column in range(columns):
            top = pixels[column, y]
            bottom = pixels[column, y + 1]
            top_hex = f"#{top[0]:02x}{top[1]:02x}{top[2]:02x}"
            bottom_hex = f"#{bottom[0]:02x}{bottom[1]:02x}{bottom[2]:02x}"
            text.append("▀", style=f"{top_hex} on {bottom_hex}")
        if row + 1 < rows:
            text.append("\n")
    return text, None


def render_image_text(image, max_side=64):
    side = max(8, int(max_side))
    if side % 2:
        side -= 1
    return render_canvas_text(image, side, side // 2)


def render_viewport_image(geometry, tiles, theme="light"):
    if Image is None:
        return None, "Pillow is not installed"
    columns = int(geometry["columns"])
    rows = int(geometry["rows"])
    canvas_width, canvas_height = geometry["canvas_size"]
    background = (17, 24, 39) if theme == "dark" else (226, 232, 240)
    canvas = Image.new("RGB", (canvas_width, canvas_height), background)
    min_tx = int(geometry["min_tx"])
    min_ty = int(geometry["min_ty"])
    placed = 0
    resize = _resample()
    for (tile_x, tile_y), data in tiles.items():
        image, error = decode_tile(data)
        if image is None:
            continue
        if image.size != (TILE_PIXELS, TILE_PIXELS):
            image = image.resize((TILE_PIXELS, TILE_PIXELS), resize)
        canvas.paste(
            image,
            ((tile_x - min_tx) * TILE_PIXELS, (tile_y - min_ty) * TILE_PIXELS),
        )
        placed += 1
    if placed == 0:
        return None, "no decodable tiles in view"
    try:
        cropped = canvas.resize(
            geometry["output_size"],
            resize,
            box=geometry["box"],
        )
    except Exception:
        x0, y0, x1, y1 = geometry["box"]
        box = (
            max(0, min(canvas_width - 1, int(round(x0)))),
            max(0, min(canvas_height - 1, int(round(y0)))),
            max(1, min(canvas_width, int(round(x1)))),
            max(1, min(canvas_height, int(round(y1)))),
        )
        if box[2] <= box[0]:
            box = (box[0], box[1], min(canvas_width, box[0] + 1), box[3])
        if box[3] <= box[1]:
            box = (box[0], box[1], box[2], min(canvas_height, box[1] + 1))
        cropped = canvas.crop(box).resize(geometry["output_size"], resize)
    if ImageDraw is not None:
        draw = ImageDraw.Draw(cropped)
        cx = columns // 2
        cy = rows
        radius = 3
        color = (239, 68, 68)
        draw.line((cx - radius, cy, cx + radius, cy), fill=color, width=1)
        draw.line((cx, cy - radius, cx, cy + radius), fill=color, width=1)
    return render_canvas_text(cropped, columns, rows)


class TileCanvas(Static):
    can_focus = True


class TilePreviewScreen(ModalScreen):
    BINDINGS = [
        Binding("escape", "close", "Close"),
        Binding("q", "close", "Close", show=False),
        Binding("left", "pan_left", "Left", show=False),
        Binding("right", "pan_right", "Right", show=False),
        Binding("up", "pan_up", "Up", show=False),
        Binding("down", "pan_down", "Down", show=False),
        Binding("plus", "zoom_in", "Zoom in", show=False),
        Binding("equals_sign", "zoom_in", "Zoom in", show=False),
        Binding("minus", "zoom_out", "Zoom out", show=False),
        Binding("t", "toggle_theme", "Theme", show=False),
        Binding("r", "reload", "Reload", show=False),
        Binding("0", "recenter", "Recenter", show=False),
        Binding("home", "recenter", "Recenter", show=False),
    ]
    DEFAULT_CSS = """
    TilePreviewScreen {
        layout: vertical;
        background: $background;
    }
    #tile-preview-header {
        height: 1;
        padding: 0 1;
        background: $panel;
    }
    #tile-preview-map {
        height: 1fr;
        width: 1fr;
        padding: 0 1;
        background: $surface;
    }
    #tile-preview-meta {
        height: 2;
        padding: 0 1;
        background: $panel;
    }
    """
    PAN_TILES = 0.5
    CACHE_LIMIT = 160

    def __init__(
        self,
        root,
        payload=None,
        *,
        ssh_host="",
        ssh_key="",
        remote_root="",
    ):
        super().__init__()
        self.root = str(root)
        self.payload = payload if isinstance(payload, dict) else {}
        self.ssh_host = ssh_host
        self.ssh_key = ssh_key
        self.remote_root = remote_root
        self.manifest = self.payload.get("manifest") if isinstance(self.payload.get("manifest"), dict) else {}
        self.current_version = str(
            self.payload.get("current")
            or self.payload.get("version")
            or self.manifest.get("version")
            or "-"
        )
        self.theme = "light"
        lat, lng, zoom, min_zoom, max_zoom = preview_defaults(self.payload)
        self.min_zoom = min_zoom
        self.max_zoom = max_zoom
        self.z = zoom
        self.center_x, self.center_y = lat_lng_to_tile_float(lat, lng, self.z)
        self._cache = OrderedDict()
        self._cache_lock = threading.Lock()
        self._errors = {}
        self._current_keys = []
        self._geometry = None
        self._generation = 0
        self.loading = False
        self._ready = False

    def render_header(self):
        lat, lng = tile_float_to_lat_lng(self.center_x, self.center_y, self.z)
        manifest_version = self.manifest.get("version")
        if self.manifest.get("fetched") and manifest_version:
            match_label = "match" if self.manifest.get("matches") else "mismatch"
            match_style = "bold green" if self.manifest.get("matches") else "bold red"
        else:
            match_label = "unknown"
            match_style = "bold yellow"
        return Text.assemble(
            (" MAP PREVIEW ", "bold reverse"),
            ("  ", ""),
            (self.theme, "bold cyan" if self.theme == "dark" else "bold yellow"),
            ("  z", "dim"),
            (str(self.z), "bold"),
            ("  ", ""),
            (f"{lat:.4f},{lng:.4f}", "bold"),
            ("  current ", "dim"),
            (self.current_version or "-", "bold"),
            ("  manifest ", "dim"),
            (match_label, match_style),
        )

    def compose(self) -> ComposeResult:
        yield Static(id="tile-preview-header")
        yield TileCanvas(id="tile-preview-map")
        yield Static(id="tile-preview-meta")

    def on_mount(self) -> None:
        self._ready = True
        self._update_header()
        self.call_after_refresh(self._focus_canvas)
        self._request_view()

    def _focus_canvas(self) -> None:
        try:
            self.query_one("#tile-preview-map", TileCanvas).focus()
        except Exception:
            pass

    def _update_header(self) -> None:
        try:
            self.query_one("#tile-preview-header", Static).update(self.render_header())
        except Exception:
            pass

    def _size_basis(self):
        try:
            size = self.app.size
            width = size.width
            height = size.height
        except Exception:
            width, height = 120, 40
        columns = max(16, int(width) - 2)
        rows = max(4, int(height) - 3)
        return columns, rows

    def _cached(self, key):
        with self._cache_lock:
            data = self._cache.get(key)
            if data is not None:
                self._cache.move_to_end(key)
                return data
        return None

    def _store_cache(self, key, data):
        with self._cache_lock:
            self._cache[key] = data
            self._cache.move_to_end(key)
            while len(self._cache) > self.CACHE_LIMIT:
                self._cache.popitem(last=False)

    def _request_view(self, reload=False):
        columns, rows = self._size_basis()
        geometry = viewport_geometry(
            self.center_x,
            self.center_y,
            self.z,
            columns,
            rows,
        )
        self._geometry = geometry
        self._generation += 1
        generation = self._generation
        self._current_keys = [
            (self.theme, self.z, tile_x, tile_y)
            for tile_x, tile_y in geometry["valid"]
        ]
        if reload:
            with self._cache_lock:
                for key in self._current_keys:
                    self._cache.pop(key, None)
            for key in self._current_keys:
                self._errors.pop(key, None)
        missing = [key for key in self._current_keys if self._cached(key) is None]
        self.loading = bool(missing)
        self._render_view()
        if missing:
            self._load_tiles(generation, missing)

    @work(thread=True, exclusive=True, group="tile")
    def _load_tiles(self, generation, keys):
        try:
            results = read_tiles(
                keys,
                root=self.root,
                ssh_host=self.ssh_host,
                ssh_key=self.ssh_key,
                remote_root=self.remote_root,
            )
        except Exception as error:
            results = {key: (None, str(error)) for key in keys}
        errors = {}
        for key in keys:
            data, error = results.get(key, (None, "tile unavailable"))
            if data:
                self._store_cache(key, data)
            else:
                errors[key] = error or "tile unavailable"
        try:
            self.app.call_from_thread(self._apply_tiles, generation, errors)
        except Exception:
            pass

    def _apply_tiles(self, generation, errors):
        if generation != self._generation:
            return
        try:
            if self.app.screen is not self:
                return
        except Exception:
            return
        self._errors.update(errors)
        self.loading = False
        self._render_view()

    def _collect_visible(self, geometry):
        tiles = {}
        missing = 0
        errors = []
        total_bytes = 0
        for tile_x, tile_y in geometry["valid"]:
            key = (self.theme, self.z, tile_x, tile_y)
            data = self._cached(key)
            if data is not None:
                tiles[(tile_x, tile_y)] = data
                total_bytes += len(data)
            else:
                missing += 1
                error = self._errors.get(key)
                if error and error not in errors:
                    errors.append(error)
        return tiles, missing, errors, total_bytes

    def _meta_text(self, geometry, loaded, missing, errors, total_bytes):
        lat, lng = tile_float_to_lat_lng(self.center_x, self.center_y, self.z)
        tile_cols = geometry["max_tx"] - geometry["min_tx"] + 1
        tile_rows = geometry["max_ty"] - geometry["min_ty"] + 1
        total = len(self._current_keys)
        line = Text()
        line.append(
            f" {self.theme}",
            "bold cyan" if self.theme == "dark" else "bold yellow",
        )
        line.append(
            f" · z{self.z} {lat:.4f},{lng:.4f} · {tile_cols}×{tile_rows} tiles"
            f" · loaded {loaded}/{total}",
            "bold",
        )
        if geometry["outside"]:
            line.append(f" · {geometry['outside']} outside grid", "dim")
        if self.loading:
            line.append(f" · loading {missing}…", "bold cyan")
        elif missing:
            line.append(f" · {missing} missing", "bold yellow")
            if errors:
                line.append(f" ({str(errors[0])[:48]})", "bold red")
        else:
            line.append(" · fetch OK", "bold green")
        if total_bytes:
            line.append(f" · {size_text(total_bytes)}", "dim")
        line.append("\n ")
        try:
            narrow = self.app.size.width < 76
        except Exception:
            narrow = False
        if narrow:
            hints = "arrows pan · +/- zoom · t theme · r reload · 0 home · Esc close"
        else:
            hints = "arrows pan  +/- zoom  t light/dark  r reload  0 recenter  Esc close"
        line.append(hints, "dim")
        return line

    def _render_view(self):
        if not self._ready:
            return
        geometry = self._geometry
        if geometry is None:
            return
        tiles, missing, errors, total_bytes = self._collect_visible(geometry)
        canvas = self.query_one("#tile-preview-map", TileCanvas)
        meta = self.query_one("#tile-preview-meta", Static)
        if tiles:
            text, error = render_viewport_image(geometry, tiles, theme=self.theme)
            if text is not None:
                canvas.update(text)
            else:
                canvas.update(Text(
                    f" {error or 'render unavailable'}",
                    style="bold yellow",
                ))
        elif self.loading:
            canvas.update(Text(
                f" Loading {len(self._current_keys)} map tiles from {self.current_version}…",
                style="bold cyan",
            ))
        else:
            detail = errors[0] if errors else "tile not present in current version"
            canvas.update(Text(
                f" No map tiles available — {str(detail)[:140]}",
                style="bold yellow",
            ))
        meta.update(self._meta_text(
            geometry,
            len(tiles),
            missing,
            errors,
            total_bytes,
        ))
        self._update_header()

    def on_resize(self, _event) -> None:
        if getattr(self, "_ready", False):
            self._request_view()

    def _pan(self, dx, dy):
        world = float(1 << self.z)
        self.center_x = clamp(self.center_x + dx, 0.0, world)
        self.center_y = clamp(self.center_y + dy, 0.0, world)
        self._request_view()

    def action_pan_left(self) -> None:
        self._pan(-self.PAN_TILES, 0.0)

    def action_pan_right(self) -> None:
        self._pan(self.PAN_TILES, 0.0)

    def action_pan_up(self) -> None:
        self._pan(0.0, -self.PAN_TILES)

    def action_pan_down(self) -> None:
        self._pan(0.0, self.PAN_TILES)

    def _zoom(self, delta):
        target = clamp(self.z + delta, self.min_zoom, self.max_zoom)
        if target == self.z:
            return
        lat, lng = tile_float_to_lat_lng(self.center_x, self.center_y, self.z)
        self.z = target
        self.center_x, self.center_y = lat_lng_to_tile_float(lat, lng, self.z)
        self._request_view()

    def action_zoom_in(self) -> None:
        self._zoom(1)

    def action_zoom_out(self) -> None:
        self._zoom(-1)

    def action_toggle_theme(self) -> None:
        self.theme = "dark" if self.theme == "light" else "light"
        self._request_view()

    def action_reload(self) -> None:
        self._request_view(reload=True)

    def action_recenter(self) -> None:
        lat, lng, zoom, min_zoom, max_zoom = preview_defaults(self.payload)
        self.min_zoom = min_zoom
        self.max_zoom = max_zoom
        self.z = zoom
        self.center_x, self.center_y = lat_lng_to_tile_float(lat, lng, self.z)
        self._request_view()

    def action_close(self) -> None:
        self.dismiss(None)
