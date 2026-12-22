import {haversineMeters} from "./geo";

interface LatLng {
  lat: number;
  lng: number;
}

type Ring = Array<[number, number]>;

interface RouteStep {
  at: [number, number];
  kind: string;
  street?: string;
  distMeters: number;
  durationSec: number;
}

const maneuverKind = (type: unknown): string => {
  switch (type) {
  case 1:
  case 2:
  case 3:
    return "start";
  case 4:
  case 5:
  case 6:
    return "destination";
  case 7:
  case 8:
  case 22:
  case 23:
  case 24:
    return "continue";
  case 9:
    return "slight-right";
  case 16:
    return "slight-left";
  case 10:
    return "turn-right";
  case 15:
    return "turn-left";
  case 11:
    return "sharp-right";
  case 14:
    return "sharp-left";
  case 12:
  case 13:
    return "uturn";
  case 17:
  case 18:
  case 19:
    return "ramp";
  case 20:
  case 21:
    return "exit";
  case 25:
    return "merge";
  case 26:
  case 27:
    return "roundabout";
  case 28:
  case 29:
    return "ferry";
  default:
    return "other";
  }
};

const maneuversOf = (
  leg: unknown,
  localToGlobal: number[],
  coords: Array<[number, number]>,
): RouteStep[] => {
  const raw = (leg as {maneuvers?: unknown})?.maneuvers;
  if (!Array.isArray(raw)) return [];
  const out: RouteStep[] = [];
  for (const m of raw) {
    const rec = m as {
      type?: unknown;
      street_names?: unknown;
      begin_shape_index?: unknown;
      length?: unknown;
      time?: unknown;
    };
    if (typeof rec.type !== "number") continue;
    const local = rec.begin_shape_index;
    if (
      typeof local !== "number" ||
      local < 0 ||
      local >= localToGlobal.length
    ) {
      continue;
    }
    const at = coords[localToGlobal[local]];
    if (!at) continue;
    const names = Array.isArray(rec.street_names) ? rec.street_names : [];
    const firstName = names[0];
    let street: string | undefined;
    if (typeof firstName === "string" && firstName.length > 0) {
      street = firstName;
    }
    out.push({
      at: [at[0], at[1]],
      kind: maneuverKind(rec.type),
      ...(street === undefined ? {} : {street}),
      distMeters:
        typeof rec.length === "number" ? Math.max(0, rec.length * 1000) : 0,
      durationSec: typeof rec.time === "number" ? Math.max(0, rec.time) : 0,
    });
  }
  return out;
};

interface ValhallaRoute {
  geometry: {type: "LineString"; coordinates: Array<[number, number]>};
  distanceMeters: number;
  durationSeconds: number;
  steps?: RouteStep[];
}

class ServiceError extends Error {
  statusCode: number;
  constructor(message: string, statusCode = 500) {
    super(message);
    this.statusCode = statusCode;
  }
}

const valhallaUrl = (): string =>
  process.env.VALHALLA_URL || "http://localhost:8002";
const valhallaAuthToken = (): string =>
  (process.env.VALHALLA_AUTH_TOKEN ?? "").trim();
const valhallaHeaders = (): Record<string, string> => {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
  };
  const token = valhallaAuthToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  return headers;
};
const VALHALLA_TIMEOUT_MS = 15000;
const TILES_STATUS_TTL_MS = 60000;
const TILES_STATUS_TIMEOUT_MS = 1000;
let tilesStatusCache: {value: number | null; at: number} | null = null;
const clearTilesStatusCache = (): void => {
  tilesStatusCache = null;
};
const tilesLastModified = async (): Promise<number | null> => {
  const now = Date.now();
  if (tilesStatusCache && now - tilesStatusCache.at < TILES_STATUS_TTL_MS) {
    return tilesStatusCache.value;
  }
  try {
    const response = await fetch(`${valhallaUrl()}/status`, {
      headers: valhallaHeaders(),
      signal: AbortSignal.timeout(TILES_STATUS_TIMEOUT_MS),
    });
    if (!response.ok) {
      tilesStatusCache = {value: null, at: now};
      return null;
    }
    const body = (await response.json()) as {
      tileset_last_modified?: unknown;
    };
    const raw = body?.tileset_last_modified;
    const value =
      typeof raw === "number" && Number.isFinite(raw) && raw > 0 ?
        raw :
        null;
    tilesStatusCache = {value, at: now};
    return value;
  } catch {
    tilesStatusCache = {value: null, at: now};
    return null;
  }
};
const COSTING_SCOOTER = "motor_scooter";
const COSTING_AUTO = "auto";
const COSTING_PEDESTRIAN = "pedestrian";
const VALHALLA_COSTING = COSTING_SCOOTER;
const autoMaxDistance = (): number =>
  Number(process.env.VALHALLA_AUTO_MAX_DISTANCE ?? "");
const CAR_VEHICLE_TYPES = new Set(["CAR", "VAN", "TRUCK"]);
const RING_STEPS = 32;

const isCarVehicle = (vehicleType?: string): boolean =>
  typeof vehicleType === "string" && CAR_VEHICLE_TYPES.has(vehicleType);

const costingForVehicle = (vehicleType?: string): string =>
  isCarVehicle(vehicleType) ? COSTING_AUTO : COSTING_SCOOTER;

const costingForMode = (mode?: string, vehicleType?: string): string => {
  if (mode === "foot") return COSTING_PEDESTRIAN;
  return costingForVehicle(vehicleType);
};

const decodePolyline6 = (encoded: string): Array<[number, number]> => {
  const factor = 1e6;
  const coords: Array<[number, number]> = [];
  let index = 0;
  let lat = 0;
  let lng = 0;
  while (index < encoded.length) {
    let shift = 0;
    let result = 0;
    let byte = 0;
    do {
      byte = encoded.charCodeAt(index++) - 63;
      result |= (byte & 0x1f) << shift;
      shift += 5;
    } while (byte >= 0x20);
    lat += result & 1 ? ~(result >> 1) : result >> 1;
    shift = 0;
    result = 0;
    do {
      byte = encoded.charCodeAt(index++) - 63;
      result |= (byte & 0x1f) << shift;
      shift += 5;
    } while (byte >= 0x20);
    lng += result & 1 ? ~(result >> 1) : result >> 1;
    coords.push([lng / factor, lat / factor]);
  }
  return coords;
};

const circleToRing = (
  lat: number,
  lng: number,
  radiusMeters: number,
  steps = RING_STEPS,
): Ring => {
  if (
    !Number.isFinite(lat) ||
    !Number.isFinite(lng) ||
    !Number.isFinite(radiusMeters) ||
    radiusMeters <= 0
  ) {
    return [];
  }
  const count = Math.max(8, Math.floor(steps));
  const ring: Ring = [];
  const cosLat = Math.cos((lat * Math.PI) / 180);
  for (let i = 0; i < count; i++) {
    const angle = (2 * Math.PI * i) / count;
    ring.push([
      lng + (radiusMeters * Math.sin(angle)) / (111320 * cosLat),
      lat + (radiusMeters * Math.cos(angle)) / 111320,
    ]);
  }
  const first = ring[0];
  ring.push([first[0], first[1]]);
  return ring;
};

const readErrorMessage = async (response: Response): Promise<string> => {
  const body = (await response.json().catch(() => null)) as {
    error?: unknown;
    error_code?: unknown;
  } | null;
  if (typeof body?.error === "string") return body.error;
  if (typeof body?.error_code === "number") return String(body.error_code);
  return "";
};

const parseTrip = (trip: unknown): ValhallaRoute => {
  const legs = (trip as {legs?: unknown})?.legs;
  if (!Array.isArray(legs) || legs.length === 0) {
    throw new ServiceError("No route found", 404);
  }
  const coords: Array<[number, number]> = [];
  const steps: RouteStep[] = [];
  for (const leg of legs) {
    const shape = (leg as {shape?: unknown})?.shape;
    if (typeof shape !== "string" || shape.length === 0) {
      throw new ServiceError("No route found", 404);
    }
    const localToGlobal: number[] = [];
    for (const pt of decodePolyline6(shape)) {
      const prev = coords[coords.length - 1];
      if (
        prev &&
        Math.abs(prev[0] - pt[0]) < 1e-9 &&
        Math.abs(prev[1] - pt[1]) < 1e-9
      ) {
        localToGlobal.push(coords.length - 1);
        continue;
      }
      localToGlobal.push(coords.length);
      coords.push(pt);
    }
    for (const s of maneuversOf(leg, localToGlobal, coords)) steps.push(s);
  }
  if (coords.length < 2) {
    throw new ServiceError("No route found", 404);
  }
  const summary = (trip as {summary?: unknown})?.summary ?? {};
  const length = (summary as {length?: unknown})?.length;
  const time = (summary as {time?: unknown})?.time;
  const distanceMeters = typeof length === "number" ? length * 1000 : NaN;
  const durationSeconds = typeof time === "number" ? time : NaN;
  if (!Number.isFinite(distanceMeters) || !Number.isFinite(durationSeconds)) {
    throw new ServiceError("No route found", 404);
  }
  return {
    geometry: {type: "LineString", coordinates: coords},
    distanceMeters,
    durationSeconds,
    steps,
  };
};

const MAX_ALTERNATES = 4;
const SIGNATURE_SAMPLES = 32;
const SIGNATURE_PRECISION = 5;

const routeSignature = (geometry: unknown): string => {
  const coords = (geometry as {coordinates?: unknown})?.coordinates;
  if (!Array.isArray(coords) || coords.length === 0) return "";
  const parts: string[] = [String(coords.length)];
  const step = Math.max(1, Math.floor(coords.length / SIGNATURE_SAMPLES));
  for (let i = 0; i < coords.length; i += step) {
    const pt = coords[i] as [number, number] | undefined;
    if (!Array.isArray(pt)) return "";
    const [lng, lat] = pt;
    if (!Number.isFinite(lng) || !Number.isFinite(lat)) return "";
    parts.push(
      `${lng.toFixed(SIGNATURE_PRECISION)},` +
        lat.toFixed(SIGNATURE_PRECISION),
    );
  }
  const last = coords[coords.length - 1] as [number, number];
  parts.push(
    `${last[0].toFixed(SIGNATURE_PRECISION)},` +
      last[1].toFixed(SIGNATURE_PRECISION),
  );
  return parts.join("|");
};

const dedupeRoutes = <T extends {geometry?: unknown}>(routes: T[]): T[] => {
  const seen = new Set<string>();
  const unique: T[] = [];
  for (const route of routes) {
    const signature = routeSignature(route.geometry);
    if (signature === "") {
      unique.push(route);
      continue;
    }
    if (seen.has(signature)) continue;
    seen.add(signature);
    unique.push(route);
  }
  return unique;
};

interface RouteOptions {
  avoidTolls?: boolean;
}

const postRoutes = async (
  locations: LatLng[],
  excludePolygons: Ring[] = [],
  maxAlternates = 1,
  costing: string = VALHALLA_COSTING,
  options: RouteOptions = {},
): Promise<ValhallaRoute[]> => {
  const want = Math.max(
    1,
    Math.min(maxAlternates, MAX_ALTERNATES + 1),
  );
  if (
    costing === COSTING_AUTO &&
    autoMaxDistance() > 0 &&
    locations.length >= 2
  ) {
    const span = haversineMeters(
      locations[0].lat,
      locations[0].lng,
      locations[locations.length - 1].lat,
      locations[locations.length - 1].lng,
    );
    if (span > autoMaxDistance()) {
      throw new ServiceError("Route exceeds the auto distance limit", 400);
    }
  }
  const body: Record<string, unknown> = {
    locations: locations.map((p) => ({lat: p.lat, lon: p.lng})),
    costing,
  };
  if (options.avoidTolls === true && costing === COSTING_AUTO) {
    body.costing_options = {
      auto: {
        use_tolls: 0,
        toll_booth_penalty: 1800,
      },
    };
  }
  if (want > 1 && locations.length === 2) {
    body.alternates = want - 1;
  }
  const rings = excludePolygons.filter((ring) => ring.length >= 4);
  if (rings.length > 0) body.exclude_polygons = rings;
  let response: Response | null = null;
  const attempts = 3;
  for (let attempt = 0; attempt < attempts; attempt++) {
    try {
      response = await fetch(`${valhallaUrl()}/route`, {
        method: "POST",
        headers: valhallaHeaders(),
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(VALHALLA_TIMEOUT_MS),
      });
      break;
    } catch {
      response = null;
      if (attempt + 1 >= attempts) {
        throw new ServiceError("Routing service unreachable");
      }
      await new Promise((resolve) => setTimeout(resolve, 250 * (attempt + 1)));
    }
  }
  if (!response) {
    throw new ServiceError("Routing service unreachable");
  }
  if (!response.ok) {
    const message = await readErrorMessage(response);
    if (
      response.status === 400 &&
      (/no path could be found/i.test(message) || message === "442")
    ) {
      throw new ServiceError("No route found", 404);
    }
    if (response.status === 400) {
      throw new ServiceError(
        `Routing request rejected${message ? `: ${message}` : ""}`,
        400,
      );
    }
    throw new ServiceError(`Routing service returned ${response.status}`);
  }
  const data = (await response.json()) as {
    trip?: unknown;
    alternates?: Array<{trip?: unknown}>;
  };
  const routes = [parseTrip(data?.trip)];
  for (const alt of data?.alternates ?? []) {
    try {
      routes.push(parseTrip(alt?.trip));
    } catch {
      continue;
    }
  }
  return dedupeRoutes(routes);
};

const postRoute = async (
  locations: LatLng[],
  excludePolygons: Ring[] = [],
  costing: string = VALHALLA_COSTING,
  options: RouteOptions = {},
): Promise<ValhallaRoute> => {
  const routes = await postRoutes(
    locations,
    excludePolygons,
    1,
    costing,
    options,
  );
  return routes[0];
};

export {
  postRoute,
  postRoutes,
  decodePolyline6,
  circleToRing,
  dedupeRoutes,
  isCarVehicle,
  costingForVehicle,
  costingForMode,
  valhallaUrl,
  valhallaAuthToken,
  valhallaHeaders,
  tilesLastModified,
  clearTilesStatusCache,
  VALHALLA_COSTING,
  COSTING_SCOOTER,
  COSTING_AUTO,
  COSTING_PEDESTRIAN,
  autoMaxDistance,
  ServiceError,
  LatLng,
  Ring,
  RouteOptions,
  ValhallaRoute,
  RouteStep,
  maneuverKind,
};
