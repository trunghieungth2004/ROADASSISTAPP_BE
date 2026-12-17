import {createHash} from "crypto";
import type {LatLng} from "../../utils/valhalla";
import * as tollCacheRepository from "../../repository/tollCacheRepository";
import {TollProviderError} from "./errors";
import {vietmapProvider} from "./vietmapProvider";
import type {
  TollGeometry,
  TollProvider,
  TollQuote,
  TollVehicle,
} from "./types";

const DEFAULT_CACHE_SECONDS = 86400;
const AVOID_TOLLS_WARNING =
  "No toll-free route found; this route still uses toll roads.";

const enabled = (): boolean => process.env.TOLL_ENABLED === "true";

const cacheSeconds = (): number => {
  const value = Number(process.env.TOLL_CACHE_SECONDS ?? DEFAULT_CACHE_SECONDS);
  return Number.isFinite(value) && value > 0 ? value : DEFAULT_CACHE_SECONDS;
};

const carrier = (): TollProvider | null => {
  if (!enabled()) return null;
  const provider = (process.env.TOLL_PROVIDER ?? "vietmap").toLowerCase();
  if (provider === "vietmap") return vietmapProvider;
  return null;
};

const isTollApplicable = (mode?: string, vehicleType?: string): boolean => {
  if (mode === "foot") return false;
  const type = (vehicleType ?? "").toUpperCase();
  if (type === "BIKE") return false;
  if (type === "CAR" || type === "VAN" || type === "TRUCK") return true;
  return mode === "car";
};

const policyQuote = (mode?: string, vehicleType?: string): TollQuote => {
  const type = (vehicleType ?? "").toUpperCase();
  const bike = type === "BIKE" || mode === "scooter";
  return {
    applicable: false,
    currency: "VND",
    total: 0,
    estimated: false,
    source: "policy",
    fetchedAt: new Date().toISOString(),
    stations: [],
    reason: bike ? "motorbikes_exempt" : "not_applicable",
  };
};

const vehicleFor = (mode?: string, vehicleType?: string): TollVehicle => {
  const type = (vehicleType ?? "").toUpperCase();
  if (type === "TRUCK") {
    const raw = Number(process.env.TOLL_TRUCK_CAPACITY_KG ?? 2000);
    return {
      kind: "truck",
      capacityKg: Number.isFinite(raw) && raw > 0 ? raw : 2000,
    };
  }
  if (type === "CONTAINER") {
    const raw = Number(process.env.TOLL_CONTAINER_FEET ?? 40);
    return {
      kind: "container",
      containerFeet: Number.isFinite(raw) && raw > 0 ? raw : 40,
    };
  }
  return {kind: "car"};
};

const roundedPoints = (points: LatLng[]): string =>
  points
    .map((point) => `${point.lat.toFixed(5)},${point.lng.toFixed(5)}`)
    .join(";");

const roundedGeometry = (geometry: TollGeometry): string =>
  geometry.coordinates
    .map((point) => `${point[0].toFixed(5)},${point[1].toFixed(5)}`)
    .join(";");

const hashKey = (value: string): string =>
  createHash("sha256").update(value).digest("hex");

const vehicleKey = (vehicle: TollVehicle): string =>
  `${vehicle.kind}:${vehicle.capacityKg ?? ""}:${vehicle.containerFeet ?? ""}`;

const odKey = (points: LatLng[], vehicle: TollVehicle): string =>
  hashKey(`od:${vehicleKey(vehicle)}:${roundedPoints(points)}`);

const geometryKey = (geometry: TollGeometry, vehicle: TollVehicle): string =>
  hashKey(`geometry:${vehicleKey(vehicle)}:${roundedGeometry(geometry)}`);

const withAvoidWarning = (
  quote: TollQuote,
  avoidTolls?: boolean,
): TollQuote => {
  if (!avoidTolls || quote.total <= 0 || quote.warning !== undefined) {
    return quote;
  }
  return {...quote, warning: AVOID_TOLLS_WARNING};
};

const quoteForRoute = async ({
  points,
  mode,
  vehicleType,
  avoidTolls,
}: {
  points: LatLng[];
  mode?: string;
  vehicleType?: string;
  avoidTolls?: boolean;
}): Promise<TollQuote | null> => {
  if (!isTollApplicable(mode, vehicleType)) {
    return policyQuote(mode, vehicleType);
  }
  const provider = carrier();
  if (!provider) return null;
  if (points.length < 2) return null;
  const vehicle = vehicleFor(mode, vehicleType);
  const key = odKey(points, vehicle);
  try {
    const cached = await tollCacheRepository.find(key);
    if (cached) return withAvoidWarning(cached, avoidTolls);
  } catch {
    void 0;
  }
  try {
    const quote = await provider.quoteByOd(points, vehicle);
    await tollCacheRepository
      .save(key, quote, cacheSeconds())
      .catch(() => undefined);
    return withAvoidWarning(quote, avoidTolls);
  } catch (error) {
    if (error instanceof TollProviderError) throw error;
    throw new TollProviderError("Toll quote failed", 502, true);
  }
};

const quoteForGeometry = async ({
  geometry,
  originLat,
  originLng,
  destLat,
  destLng,
  stops,
  mode,
  vehicleType,
  avoidTolls,
}: {
  geometry: TollGeometry;
  originLat: number;
  originLng: number;
  destLat: number;
  destLng: number;
  stops?: LatLng[];
  mode?: string;
  vehicleType?: string;
  avoidTolls?: boolean;
}): Promise<TollQuote | null> => {
  if (!isTollApplicable(mode, vehicleType)) {
    return policyQuote(mode, vehicleType);
  }
  const provider = carrier();
  if (!provider) return null;
  const vehicle = vehicleFor(mode, vehicleType);
  const quoteByOdFallback = async (): Promise<TollQuote | null> => {
    const points: LatLng[] = [
      {lat: originLat, lng: originLng},
      ...(stops ?? []),
      {lat: destLat, lng: destLng},
    ];
    return quoteForRoute({points, mode, vehicleType, avoidTolls});
  };
  if (!provider.quoteByGeometry) {
    return quoteByOdFallback();
  }
  const key = geometryKey(geometry, vehicle);
  try {
    const cached = await tollCacheRepository.find(key);
    if (cached) return withAvoidWarning(cached, avoidTolls);
  } catch {
    void 0;
  }
  try {
    const quote = await provider.quoteByGeometry(geometry, vehicle);
    await tollCacheRepository
      .save(key, quote, cacheSeconds())
      .catch(() => undefined);
    return withAvoidWarning(quote, avoidTolls);
  } catch (error) {
    if (error instanceof TollProviderError) {
      if (error.statusCode === 422 || error.statusCode === 400) {
        return quoteByOdFallback();
      }
    }
    return quoteByOdFallback();
  }
};

export {
  quoteForRoute,
  quoteForGeometry,
  isTollApplicable,
  policyQuote,
  vehicleFor,
  enabled,
  AVOID_TOLLS_WARNING,
};
