import json
import math
import re
import unicodedata
from array import array
from dataclasses import dataclass
from pathlib import Path


BASE32 = "0123456789bcdefghjkmnpqrstuvwxyz"
HCMC_BOUNDS = (8.62, 106.32, 11.51, 107.58)
DEFAULT_BOUNDARY = Path(__file__).resolve().parents[1] / "data" / "hcmc_boundary.json"
COMPONENT_LINK_METERS = 1500
AMBIGUOUS_SPAN_METERS = 2000
COMPONENT_ANCHOR_MAX_METERS = 5000
MERGE_PREFIXES = (
    "duong",
    "pho",
    "dai lo",
    "tinh lo",
    "huyen lo",
    "hem",
    "kiet",
    "nga ba",
    "nga tu",
    "nut giao",
)


def normalise(text: str) -> str:
    value = (text or "").lower().replace("đ", "d")
    value = unicodedata.normalize("NFD", value)
    value = "".join(char for char in value if unicodedata.category(char) != "Mn")
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return " ".join(value.split())


def haversine_meters(
    lat1: float,
    lng1: float,
    lat2: float,
    lng2: float,
) -> float:
    radius = 6371000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lng2 - lng1)
    a = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2
    )
    return 2 * radius * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def split_components(
    points: list[tuple[float, float]] | tuple[tuple[float, float], ...],
    link_meters: float = COMPONENT_LINK_METERS,
) -> tuple[tuple[tuple[float, float], ...], ...]:
    if not points:
        return ()
    components: list[list[tuple[float, float]]] = []
    for point in points:
        best_index = None
        best_distance = link_meters
        for index, component in enumerate(components):
            distance = min(
                haversine_meters(point[0], point[1], other[0], other[1])
                for other in component
            )
            if distance <= best_distance:
                best_index = index
                best_distance = distance
        if best_index is None:
            components.append([point])
        else:
            components[best_index].append(point)
    components.sort(key=len, reverse=True)
    return tuple(tuple(component) for component in components)


def point_in_ring(
    lat: float,
    lng: float,
    ring: tuple[tuple[float, float], ...],
) -> bool:
    inside = False
    previous = ring[-1]
    for current in ring:
        y1, x1 = previous
        y2, x2 = current
        if ((y1 > lat) != (y2 > lat)) and (
            lng < (x2 - x1) * (lat - y1) / (y2 - y1) + x1
        ):
            inside = not inside
        previous = current
    return inside


@dataclass(frozen=True)
class HcmcBoundary:
    polygons: tuple[tuple[tuple[float, float], ...], ...]
    bounds: tuple[tuple[float, float, float, float], ...]

    def contains(self, lat: float, lng: float) -> bool:
        for polygon, (south, west, north, east) in zip(
            self.polygons,
            self.bounds,
        ):
            if not (south <= lat <= north and west <= lng <= east):
                continue
            if point_in_ring(lat, lng, polygon):
                return True
        return False

    def intersects_points(self, points) -> bool:
        for point in points or ():
            try:
                lat = float(point[0])
                lng = float(point[1])
            except (TypeError, ValueError, IndexError):
                continue
            if self.contains(lat, lng):
                return True
        return False


def boundary_path_for(gazetteer_path: str | None = None) -> str:
    candidates = []
    if gazetteer_path:
        base = Path(gazetteer_path)
        candidates.extend([
            base.parent / "hcmc_boundary.json",
            base.parent.parent / "hcmc_boundary.json",
        ])
    candidates.extend([
        DEFAULT_BOUNDARY,
        Path("/data/hcmc_boundary.json"),
        Path("/app/data/hcmc_boundary.json"),
    ])
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return str(DEFAULT_BOUNDARY)


def load_hcmc_boundary(path: str) -> HcmcBoundary | None:
    try:
        with open(path, encoding="utf-8") as handle:
            raw = json.load(handle)
    except OSError:
        return None
    polygons = []
    bounds = []
    for ring in raw.get("polygons", []):
        points = tuple(
            (float(point[0]), float(point[1]))
            for point in ring
        )
        if len(points) < 4:
            continue
        polygons.append(points)
        lats = [point[0] for point in points]
        lngs = [point[1] for point in points]
        bounds.append((min(lats), min(lngs), max(lats), max(lngs)))
    if not polygons:
        return None
    return HcmcBoundary(tuple(polygons), tuple(bounds))


def encode_geohash(lat: float, lng: float, precision: int = 7) -> str:
    lat_range = [-90.0, 90.0]
    lng_range = [-180.0, 180.0]
    result: list[str] = []
    bits = 0
    bit = 0
    value = 0
    even = True
    while len(result) < precision:
        if even:
            mid = (lng_range[0] + lng_range[1]) / 2
            if lng > mid:
                value = (value << 1) | 1
                lng_range[0] = mid
            else:
                value = value << 1
                lng_range[1] = mid
        else:
            mid = (lat_range[0] + lat_range[1]) / 2
            if lat > mid:
                value = (value << 1) | 1
                lat_range[0] = mid
            else:
                value = value << 1
                lat_range[1] = mid
        even = not even
        bit += 1
        if bit == 5:
            result.append(BASE32[value])
            bit = 0
            value = 0
    return "".join(result)


def component_span_meters(components) -> float:
    span = 0.0
    for index, component in enumerate(components):
        for other in components[index + 1:]:
            distance = min(
                haversine_meters(point[0], point[1], candidate[0], candidate[1])
                for point in component
                for candidate in other
            )
            if distance > span:
                span = distance
    return span


class GazetteerEntry:
    __slots__ = (
        "name",
        "aliases",
        "lat",
        "lng",
        "kind",
        "ambiguous",
        "generic",
        "in_hcmc",
        "manual",
        "admin_ids",
        "admin_codes",
        "span_meters",
        "entity_ids",
        "component_ids",
        "component_scopes",
        "traffic_relevant",
        "_points_flat",
        "_components_flat",
        "_component_offsets",
    )

    def __init__(
        self,
        name: str,
        aliases: tuple[str, ...],
        lat: float,
        lng: float,
        kind: str = "place",
        points: tuple[tuple[float, float], ...] = (),
        components: tuple[tuple[tuple[float, float], ...], ...] = (),
        ambiguous: bool = False,
        generic: bool = False,
        in_hcmc: bool = True,
        manual: bool = False,
        admin_ids: tuple[int, ...] = (),
        admin_codes: tuple[tuple[str, ...], ...] = (),
        span_meters: float = 0.0,
        entity_ids: tuple[str, ...] = (),
        component_ids: tuple[str, ...] = (),
        component_scopes: tuple[tuple[str, ...], ...] = (),
        traffic_relevant: bool = True,
    ) -> None:
        self.name = name
        self.aliases = tuple(aliases)
        self.lat = float(lat)
        self.lng = float(lng)
        self.kind = kind
        self.ambiguous = bool(ambiguous)
        self.generic = bool(generic)
        self.in_hcmc = bool(in_hcmc)
        self.manual = bool(manual)
        self.admin_ids = tuple(admin_ids)
        self.admin_codes = tuple(admin_codes)
        self.span_meters = float(span_meters)
        self.entity_ids = tuple(entity_ids)
        self.component_ids = tuple(component_ids)
        self.component_scopes = tuple(component_scopes)
        self.traffic_relevant = bool(traffic_relevant)
        packed_points = tuple(points) if points else ((self.lat, self.lng),)
        self._points_flat = array(
            "d",
            (
                float(value)
                for point in packed_points
                for value in (point[0], point[1])
            ),
        )
        packed_components = (
            tuple(tuple(component) for component in components if component)
            if components
            else split_components(packed_points)
        )
        if not packed_components and packed_points:
            packed_components = (packed_points,)
        self._components_flat = array(
            "d",
            (
                float(value)
                for component in packed_components
                for point in component
                for value in (point[0], point[1])
            ),
        )
        offsets = [0]
        total = 0
        for component in packed_components:
            total += len(component)
            offsets.append(total)
        self._component_offsets = tuple(offsets)
        if len(self.admin_ids) < len(packed_components):
            self.admin_ids = self.admin_ids + (0,) * (
                len(packed_components) - len(self.admin_ids)
            )
        if len(self.admin_codes) < len(packed_components):
            self.admin_codes = self.admin_codes + ((),) * (
                len(packed_components) - len(self.admin_codes)
            )
        if len(self.entity_ids) < len(packed_components):
            self.entity_ids = self.entity_ids + ("",) * (
                len(packed_components) - len(self.entity_ids)
            )
        if len(self.component_ids) < len(packed_components):
            self.component_ids = self.component_ids + ("",) * (
                len(packed_components) - len(self.component_ids)
            )
        if len(self.component_scopes) < len(packed_components):
            self.component_scopes = self.component_scopes + ((),) * (
                len(packed_components) - len(self.component_scopes)
            )

    @property
    def points(self) -> tuple[tuple[float, float], ...]:
        values = self._points_flat
        return tuple(
            (values[index], values[index + 1])
            for index in range(0, len(values), 2)
        )

    @property
    def components(self) -> tuple[tuple[tuple[float, float], ...], ...]:
        values = self._components_flat
        result = []
        offsets = self._component_offsets
        for start, end in zip(offsets, offsets[1:]):
            result.append(tuple(
                (values[index], values[index + 1])
                for index in range(start * 2, end * 2, 2)
            ))
        return tuple(result)

    def point_count(self) -> int:
        return len(self._points_flat) // 2

    def component_count(self) -> int:
        return max(0, len(self._component_offsets) - 1)

    def admin_codes_for(self, index: int) -> tuple[str, ...]:
        if 0 <= index < len(self.admin_codes):
            return self.admin_codes[index]
        return ()

    def __repr__(self) -> str:
        return (
            f"GazetteerEntry(name={self.name!r}, lat={self.lat}, "
            f"lng={self.lng}, kind={self.kind!r})"
        )

def base_name(value: str) -> str:
    text = normalise(value)
    for prefix in MERGE_PREFIXES:
        if text.startswith(f"{prefix} "):
            candidate = text[len(prefix) + 1:]
            if len(candidate) >= 4:
                text = candidate
                break
    return text


@dataclass(frozen=True)
class GazetteerMatch:
    entry: GazetteerEntry
    alias: str
    score: float
    collision_count: int = 0
    document_frequency: int = 1
    idf_weight: float = 1.0
    match_method: str = "exact"
    match_score: float = 0.0
    match_margin: float = 0.0


def resolve_gazetteer_path(configured: str, root: str | None = None) -> str:
    target = Path(configured)
    if target.suffix.lower() == ".json":
        raise RuntimeError(
            "legacy JSON gazetteer is not supported; configure a spatialite path"
        )
    candidates = [target]
    base = Path(root) if root else Path(__file__).resolve().parents[1]
    candidates.extend([
        Path("/app/data/hcmc_gazetteer.sqlite"),
        base / "data" / "hcmc_gazetteer.sqlite",
    ])
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return str(target)


def load_gazetteer(path: str, bounds: tuple[float, float, float, float]):
    target = Path(path)
    try:
        with open(target, "rb") as handle:
            header = handle.read(16)
    except OSError as error:
        raise RuntimeError(f"gazetteer database not found: {target}") from error
    if header != b"SQLite format 3\x00":
        raise RuntimeError(
            f"gazetteer must be a spatialite SQLite database: {target}"
        )
    from .geodb import GazetteerDB

    return GazetteerDB(str(target), bounds)
