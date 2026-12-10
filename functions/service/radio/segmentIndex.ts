import data from "./data/segment_index.json";

type CompactIntersection = [number, number, number, number[]];
type CompactSegment = [number, number, number, number, number];

type Point = {lat: number; lng: number};

const ROADS: string[] = data.roads;
const ROAD_NAMES: string[] =
  (data as unknown as {roadNames?: string[]}).roadNames ?? ROADS;
const NAMES: string[] = data.names;
const INTERSECTIONS: CompactIntersection[] =
  data.intersections as CompactIntersection[];
const SEGMENTS: CompactSegment[][] =
  data.segments as CompactSegment[][];

const ROAD_INDEX = new Map<string, number>();
for (let index = 0; index < ROADS.length; index += 1) {
  ROAD_INDEX.set(ROADS[index], index);
}

const ROAD_INTERSECTIONS: number[][] = ROADS.map(() => []);
for (let index = 0; index < INTERSECTIONS.length; index += 1) {
  for (const road of INTERSECTIONS[index][3]) {
    const bucket = ROAD_INTERSECTIONS[road];
    if (bucket) bucket.push(index);
  }
}

type NearestSegment = {
  segmentId: string;
  road: string;
  lat: number;
  lng: number;
  distance: number;
};

const GRID_SIZE = 0.005;
const SEGMENT_GRID = new Map<string, number[]>();

const gridKey = (lat: number, lng: number): string =>
  `${Math.floor(lat / GRID_SIZE)}:${Math.floor(lng / GRID_SIZE)}`;

for (let road = 0; road < SEGMENTS.length; road += 1) {
  for (let index = 0; index < SEGMENTS[road].length; index += 1) {
    const segment = SEGMENTS[road][index];
    const key = gridKey(segment[2], segment[3]);
    const bucket = SEGMENT_GRID.get(key);
    const encoded = road * 1_000_000 + index;
    if (bucket) bucket.push(encoded);
    else SEGMENT_GRID.set(key, [encoded]);
  }
}

const nearestSegmentAnywhere = (
  lat: number,
  lng: number,
  maxMeters: number,
): NearestSegment | null => {
  const cellLat = Math.floor(lat / GRID_SIZE);
  const cellLng = Math.floor(lng / GRID_SIZE);
  let best: NearestSegment | null = null;
  for (let deltaLat = -1; deltaLat <= 1; deltaLat += 1) {
    for (let deltaLng = -1; deltaLng <= 1; deltaLng += 1) {
      const bucket = SEGMENT_GRID.get(
        `${cellLat + deltaLat}:${cellLng + deltaLng}`,
      );
      if (!bucket) continue;
      for (const encoded of bucket) {
        const road = Math.floor(encoded / 1_000_000);
        const index = encoded % 1_000_000;
        const segment = SEGMENTS[road][index];
        const distance = haversineMeters(
          lat,
          lng,
          segment[2],
          segment[3],
        );
        if (distance > maxMeters) continue;
        if (!best || distance < best.distance) {
          best = {
            segmentId: `${ROADS[road]}#${index}`,
            road: ROAD_NAMES[road] ?? ROADS[road],
            lat: segment[2],
            lng: segment[3],
            distance,
          };
        }
      }
    }
  }
  return best;
};

const STRIP_PREFIXES = [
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
  "quoc lo",
  "xa lo",
  "cao toc",
];

const normalise = (value: string): string =>
  (value ?? "")
    .toLowerCase()
    .replace(/đ/g, "d")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^a-z0-9]+/g, " ")
    .trim();

const roadKey = (value: string): string => {
  const text = normalise(value);
  for (const prefix of STRIP_PREFIXES) {
    if (text.startsWith(`${prefix} `)) {
      const candidate = text.slice(prefix.length + 1);
      if (candidate.length >= 4) return candidate;
    }
  }
  return text;
};

const haversineMeters = (
  lat1: number,
  lng1: number,
  lat2: number,
  lng2: number,
): number => {
  const radius = 6371000;
  const phi1 = (lat1 * Math.PI) / 180;
  const phi2 = (lat2 * Math.PI) / 180;
  const deltaPhi = ((lat2 - lat1) * Math.PI) / 180;
  const deltaLambda = ((lng2 - lng1) * Math.PI) / 180;
  const a =
    Math.sin(deltaPhi / 2) ** 2 +
    Math.cos(phi1) * Math.cos(phi2) *
      Math.sin(deltaLambda / 2) ** 2;
  return 2 * radius * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
};

const intersectionPoint = (index: number): Point & {
  name?: string;
  roads: number[];
} => {
  const item = INTERSECTIONS[index];
  const name = item[2] >= 0 ? NAMES[item[2]] : undefined;
  return {lat: item[0], lng: item[1], name, roads: item[3]};
};

const roadIndicesFor = (candidate: {
  name: string;
  aliases?: string[];
}): number[] => {
  const found = new Set<number>();
  for (const value of [candidate.name, ...(candidate.aliases ?? [])]) {
    if (!value) continue;
    const index = ROAD_INDEX.get(roadKey(value));
    if (index !== undefined) found.add(index);
  }
  return [...found];
};

const roadIndexFor = (name: string): number | undefined =>
  ROAD_INDEX.get(roadKey(name));

const intersectionBetween = (
  roadIndices: number[],
  near?: Point,
): (Point & {name?: string}) | null => {
  const unique = [...new Set(roadIndices)];
  if (unique.length < 2) return null;
  unique.sort(
    (a, b) =>
      ROAD_INTERSECTIONS[a].length - ROAD_INTERSECTIONS[b].length,
  );
  const required = new Set(unique.slice(1));
  let best: (Point & {name?: string; distance: number}) | null = null;
  for (const index of ROAD_INTERSECTIONS[unique[0]]) {
    const roads = new Set(INTERSECTIONS[index][3]);
    let match = true;
    for (const road of required) {
      if (!roads.has(road)) {
        match = false;
        break;
      }
    }
    if (!match) continue;
    const point = intersectionPoint(index);
    if (!near) return point;
    const distance = haversineMeters(
      near.lat,
      near.lng,
      point.lat,
      point.lng,
    );
    if (!best || distance < best.distance) {
      best = {...point, distance};
    }
  }
  if (!best) return null;
  return {lat: best.lat, lng: best.lng, name: best.name};
};

const nearestIntersection = (
  roadIndices: number[],
  lat: number,
  lng: number,
  maxMeters: number,
): (Point & {name?: string; distance: number}) | null => {
  let best: Point & {name?: string; distance: number} | null = null;
  for (const road of new Set(roadIndices)) {
    for (const index of ROAD_INTERSECTIONS[road]) {
      const point = intersectionPoint(index);
      const distance = haversineMeters(lat, lng, point.lat, point.lng);
      if (distance <= maxMeters && (!best || distance < best.distance)) {
        best = {...point, distance};
      }
    }
  }
  return best;
};

const endpoint = (index: number): Point | null => {
  if (index < 0 || index >= INTERSECTIONS.length) return null;
  const item = INTERSECTIONS[index];
  return {lat: item[0], lng: item[1]};
};

const segmentBetween = (
  roadIndices: number[],
  from: Point,
  to: Point,
  maxMeters: number,
): (Point & {length: number}) | null => {
  let best: (Point & {length: number; score: number}) | null = null;
  for (const road of new Set(roadIndices)) {
    for (const segment of SEGMENTS[road] ?? []) {
      const start = endpoint(segment[0]);
      const end = endpoint(segment[1]);
      if (!start || !end) continue;
      const forward =
        haversineMeters(from.lat, from.lng, start.lat, start.lng) +
        haversineMeters(to.lat, to.lng, end.lat, end.lng);
      const backward =
        haversineMeters(from.lat, from.lng, end.lat, end.lng) +
        haversineMeters(to.lat, to.lng, start.lat, start.lng);
      const startDistance = Math.min(
        haversineMeters(from.lat, from.lng, start.lat, start.lng),
        haversineMeters(from.lat, from.lng, end.lat, end.lng),
      );
      const endDistance = Math.min(
        haversineMeters(to.lat, to.lng, start.lat, start.lng),
        haversineMeters(to.lat, to.lng, end.lat, end.lng),
      );
      if (startDistance > maxMeters || endDistance > maxMeters) continue;
      const score = Math.min(forward, backward);
      if (!best || score < best.score) {
        best = {
          lat: segment[2],
          lng: segment[3],
          length: segment[4],
          score,
        };
      }
    }
  }
  if (!best) return null;
  return {lat: best.lat, lng: best.lng, length: best.length};
};

const nearestSegment = (
  roadIndices: number[],
  lat: number,
  lng: number,
  maxMeters: number,
): (Point & {length: number; distance: number}) | null => {
  let best: (Point & {length: number; distance: number}) | null = null;
  for (const road of new Set(roadIndices)) {
    for (const segment of SEGMENTS[road] ?? []) {
      const distance = haversineMeters(lat, lng, segment[2], segment[3]);
      if (distance <= maxMeters && (!best || distance < best.distance)) {
        best = {
          lat: segment[2],
          lng: segment[3],
          length: segment[4],
          distance,
        };
      }
    }
  }
  return best;
};

const segmentIndexSize = (): {
  roads: number;
  intersections: number;
  segments: number;
} => ({
  roads: ROADS.length,
  intersections: INTERSECTIONS.length,
  segments: SEGMENTS.reduce((total, list) => total + list.length, 0),
});

export {
  roadKey,
  roadIndicesFor,
  roadIndexFor,
  intersectionBetween,
  nearestIntersection,
  segmentBetween,
  nearestSegment,
  nearestSegmentAnywhere,
  segmentIndexSize,
  haversineMeters,
};
export type {Point, NearestSegment};
