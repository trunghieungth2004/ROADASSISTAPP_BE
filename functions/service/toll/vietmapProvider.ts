import type {LatLng} from "../../utils/valhalla";
import {TollProviderError} from "./errors";
import type {
  TollGeometry,
  TollProvider,
  TollQuote,
  TollStation,
  TollVehicle,
} from "./types";

const DEFAULT_BASE_URL = "https://maps.vietmap.vn";
const DEFAULT_TIMEOUT_MS = 5000;
const MAX_GEOMETRY_POINTS = 200;

const baseUrl = (): string =>
  (process.env.VIETMAP_BASE_URL ?? DEFAULT_BASE_URL).replace(/\/+$/, "");

const apiKey = (): string => (process.env.VIETMAP_API_KEY ?? "").trim();

const timeoutMs = (): number => {
  const value = Number(process.env.VIETMAP_TIMEOUT_MS ?? DEFAULT_TIMEOUT_MS);
  return Number.isFinite(value) && value > 0 ? value : DEFAULT_TIMEOUT_MS;
};

const finiteNumber = (value: unknown): number | undefined =>
  typeof value === "number" && Number.isFinite(value) ? value : undefined;

const normalizeStation = (raw: unknown): TollStation | null => {
  if (!raw || typeof raw !== "object") return null;
  const value = raw as Record<string, unknown>;
  const name = typeof value.name === "string" && value.name.trim() !== "" ?
    value.name.trim() :
    "Toll station";
  const price = finiteNumber(value.price);
  if (price === undefined || price < 0) return null;
  const typeValue = typeof value.type === "string" ?
    value.type.toLowerCase() :
    "";
  const type = typeValue === "entry" || typeValue === "exit" ?
    typeValue :
    "unknown";
  const idValue = value.id;
  const id = typeof idValue === "string" || typeof idValue === "number" ?
    String(idValue) :
    undefined;
  const station: TollStation = {
    name,
    price,
    type,
  };
  if (id !== undefined) station.id = id;
  if (typeof value.address === "string" && value.address.trim() !== "") {
    station.address = value.address.trim();
  }
  const lat = finiteNumber(value.lat);
  const lng = finiteNumber(value.lng);
  if (lat !== undefined && lng !== undefined) {
    station.lat = lat;
    station.lng = lng;
  }
  return station;
};

const totalOf = (value: unknown, stations: TollStation[]): number => {
  const total = finiteNumber(value);
  if (total !== undefined && total >= 0) return total;
  return stations.reduce((sum, station) => sum + station.price, 0);
};

const fetchJson = async (url: string, init?: RequestInit): Promise<unknown> => {
  const key = apiKey();
  if (key === "") {
    throw new TollProviderError("Toll provider is not configured", 503, false);
  }
  let response: Response;
  try {
    response = await fetch(url, {
      ...init,
      headers: {
        ...(init?.headers ?? {}),
        ...(init?.method === "POST" ?
          {"Content-Type": "application/json"} :
          {}),
      },
      signal: AbortSignal.timeout(timeoutMs()),
    });
  } catch {
    throw new TollProviderError("Toll provider is unreachable", 502, true);
  }
  if (!response.ok) {
    throw new TollProviderError(
      `Toll provider returned ${response.status}`,
      response.status === 429 ? 429 : 502,
      response.status === 429 || response.status >= 500,
    );
  }
  try {
    return await response.json();
  } catch {
    throw new TollProviderError("Toll provider returned invalid JSON", 502, true);
  }
};

const vehicleName = (vehicle: TollVehicle): string => {
  if (vehicle.kind === "truck") return "truck";
  if (vehicle.kind === "container") return "container";
  return "car";
};

const matchVehicleClass = (vehicle: TollVehicle): number => {
  if (vehicle.kind === "container") {
    return (vehicle.containerFeet ?? 40) > 20 ? 5 : 4;
  }
  if (vehicle.kind === "truck") {
    const kg = vehicle.capacityKg ?? 2000;
    if (kg < 4000) return 2;
    if (kg < 10000) return 3;
    if (kg < 18000) return 4;
    return 5;
  }
  return 1;
};

const quoteByOd = async (
  points: LatLng[],
  vehicle: TollVehicle,
): Promise<TollQuote> => {
  const key = apiKey();
  if (key === "") {
    throw new TollProviderError("Toll provider is not configured", 503, false);
  }
  if (points.length < 2) {
    throw new TollProviderError("At least two points are required", 400, false);
  }
  const params = new URLSearchParams();
  params.set("apikey", key);
  for (const point of points) {
    params.append("point", `${point.lat},${point.lng}`);
  }
  params.set("vehicle", vehicleName(vehicle));
  if (vehicle.kind === "truck") {
    params.set("capacity", String(vehicle.capacityKg ?? 2000));
  }
  if (vehicle.kind === "container") {
    params.set("container_feet", String(vehicle.containerFeet ?? 40));
  }
  params.set("annotations", "toll");
  const data = await fetchJson(
    `${baseUrl()}/api/route/v4?${params.toString()}`,
  );
  const body = data as {
    code?: unknown;
    paths?: unknown;
    message?: unknown;
  };
  if (body.code !== "OK") {
    throw new TollProviderError(
      typeof body.message === "string" ? body.message : "Toll quote failed",
      502,
      true,
    );
  }
  const paths = Array.isArray(body.paths) ? body.paths : [];
  const path = paths[0];
  if (!path || typeof path !== "object") {
    throw new TollProviderError("Toll quote has no path", 502, true);
  }
  const record = path as Record<string, unknown>;
  const rawTolls = Array.isArray(record.tolls) ? record.tolls : [];
  const stations = rawTolls
    .map(normalizeStation)
    .filter((station): station is TollStation => station !== null);
  return {
    applicable: true,
    currency: "VND",
    total: totalOf(record.toll_cost, stations),
    estimated: true,
    source: "vietmap",
    fetchedAt: new Date().toISOString(),
    stations,
  };
};

const sampleCoordinates = (
  coordinates: Array<[number, number]>,
): Array<[number, number]> => {
  const valid = coordinates.filter(
    (point) =>
      Array.isArray(point) &&
      point.length >= 2 &&
      Number.isFinite(point[0]) &&
      Number.isFinite(point[1]),
  );
  if (valid.length <= MAX_GEOMETRY_POINTS) return valid;
  const step = Math.max(
    1,
    Math.ceil((valid.length - 1) / (MAX_GEOMETRY_POINTS - 1)),
  );
  const sampled: Array<[number, number]> = [];
  for (let i = 0; i < valid.length; i += step) {
    sampled.push(valid[i]);
  }
  const last = valid[valid.length - 1];
  const sampledLast = sampled[sampled.length - 1];
  if (sampledLast[0] !== last[0] || sampledLast[1] !== last[1]) {
    sampled.push(last);
  }
  return sampled;
};

const quoteByGeometry = async (
  geometry: TollGeometry,
  vehicle: TollVehicle,
): Promise<TollQuote> => {
  const key = apiKey();
  if (key === "") {
    throw new TollProviderError("Toll provider is not configured", 503, false);
  }
  const points = sampleCoordinates(geometry.coordinates);
  if (points.length < 2) {
    throw new TollProviderError("Route geometry is too short", 400, false);
  }
  const params = new URLSearchParams();
  params.set("apikey", key);
  params.set("vehicle", String(matchVehicleClass(vehicle)));
  const data = await fetchJson(
    `${baseUrl()}/api/match-tolls?${params.toString()}`,
    {
      method: "POST",
      body: JSON.stringify(points.map(([lng, lat]) => [lng, lat])),
    },
  );
  const body = data as {
    code?: unknown;
    tolls?: unknown;
    message?: unknown;
  };
  if (body.code === "ERROR_INVALID_PATH") {
    throw new TollProviderError("Toll provider could not match the route", 422, false);
  }
  if (typeof body.code === "string" && body.code !== "OK") {
    throw new TollProviderError(
      typeof body.message === "string" ? body.message : "Toll quote failed",
      502,
      true,
    );
  }
  const rawTolls = Array.isArray(body.tolls) ? body.tolls : [];
  const stations = rawTolls
    .map(normalizeStation)
    .filter((station): station is TollStation => station !== null);
  return {
    applicable: true,
    currency: "VND",
    total: stations.reduce((sum, station) => sum + station.price, 0),
    estimated: true,
    source: "vietmap",
    fetchedAt: new Date().toISOString(),
    stations,
  };
};

const vietmapProvider: TollProvider = {
  quoteByOd,
  quoteByGeometry,
};

export {vietmapProvider};
