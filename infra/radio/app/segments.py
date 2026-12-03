import json
import math
from collections import defaultdict

from .geocode import base_name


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
    value = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2
    )
    return 2 * radius * math.atan2(math.sqrt(value), math.sqrt(1 - value))


class Segments:
    def __init__(self, path: str):
        with open(path, encoding="utf-8") as handle:
            raw = json.load(handle)
        self.roads: dict[str, dict] = raw.get("roads") or {}
        self.intersections: list[dict] = raw.get("intersections") or []
        self.road_intersections: dict[str, list[int]] = defaultdict(list)
        for index, item in enumerate(self.intersections):
            for key in item.get("roads") or []:
                if key in self.roads:
                    self.road_intersections[key].append(index)

    def road_key(self, name: str) -> str:
        return base_name(name)

    def intersection_between(
        self,
        keys: list[str],
        near: tuple[float, float] | None = None,
    ) -> tuple[float, float] | None:
        unique = [key for key in dict.fromkeys(keys) if key in self.roads]
        if len(unique) < 2:
            return None
        unique.sort(key=lambda key: len(self.road_intersections[key]))
        required = set(unique[1:])
        best: tuple[float, float, float] | None = None
        for index in self.road_intersections[unique[0]]:
            item = self.intersections[index]
            roads = set(item.get("roads") or [])
            if not required.issubset(roads):
                continue
            point = (float(item["lat"]), float(item["lng"]))
            if near is None:
                return point
            distance = haversine_meters(near[0], near[1], *point)
            if best is None or distance < best[2]:
                best = (point[0], point[1], distance)
        if best is None:
            return None
        return best[0], best[1]

    def nearest_intersection(
        self,
        keys: list[str],
        lat: float,
        lng: float,
        max_meters: float,
    ) -> tuple[float, float] | None:
        best: tuple[float, float, float] | None = None
        for key in dict.fromkeys(keys):
            for index in self.road_intersections.get(key, []):
                item = self.intersections[index]
                point = (float(item["lat"]), float(item["lng"]))
                distance = haversine_meters(lat, lng, *point)
                if distance <= max_meters and (
                    best is None or distance < best[2]
                ):
                    best = (point[0], point[1], distance)
        if best is None:
            return None
        return best[0], best[1]

    def resolve(
        self,
        primary_name: str,
        anchors: list[tuple[str, float, float]],
        snap_meters: float = 300,
    ) -> tuple[float, float] | None:
        primary = self.road_key(primary_name)
        if primary not in self.roads:
            return None
        hits: list[tuple[float, float]] = []
        for name, lat, lng in anchors:
            key = self.road_key(name)
            shared = None
            if key in self.roads:
                shared = self.intersection_between([primary, key], (lat, lng))
                if shared is not None and haversine_meters(
                    lat, lng, *shared
                ) > snap_meters:
                    shared = None
            hit = shared or self.nearest_intersection(
                [primary], lat, lng, snap_meters
            )
            if hit is None:
                continue
            duplicate = any(
                haversine_meters(existing[0], existing[1], *hit) <= 40
                for existing in hits
            )
            if duplicate:
                continue
            hits.append(hit)
            if len(hits) >= 2:
                break
        if len(hits) >= 2:
            return (
                (hits[0][0] + hits[1][0]) / 2,
                (hits[0][1] + hits[1][1]) / 2,
            )
        if hits:
            return hits[0]
        return None
